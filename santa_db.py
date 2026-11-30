"""Everything Secret Santa stores, and every rule about what may happen when. It has its own file (DATA_DIR/santa.db),
apart from the prediction data: it holds the secret matches, so it never goes to the backup channel.

Sign-ups (blind) -> shuffle -> Santas send picks and guess who the codename is -> the owner posts the picks into one
forum thread per recipient (the guesses lock) -> reveal.

shortcut: SQLite is called straight from the event loop. Each call takes well under a millisecond for one server's
event, and it means two button presses can never interleave. Move to a thread if that ever stops being true.
"""
import contextlib
import json
import os
import random
import sqlite3
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone

SIGNUP, GIFTING, REVEALED = "signup", "gifting", "revealed"
MIN_PEOPLE = 3          # with two, each would be gifting the other and there's nothing to guess
MIN_PICKS, MAX_PICKS = 3, 5
IST = timezone(timedelta(hours=5, minutes=30))      # posting times are typed in India time
BAD_GUESS = "Guess someone else who has signed up for the exchange."

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS people (
    user_id INTEGER PRIMARY KEY, name TEXT NOT NULL, codename TEXT NOT NULL, codename_key TEXT NOT NULL UNIQUE,
    likes TEXT NOT NULL, dislikes TEXT NOT NULL, recipient_id INTEGER UNIQUE,
    guess_id INTEGER,            -- who this Santa thinks their recipient's codename belongs to
    santa_guess_id INTEGER,      -- who this member thinks their Santa is
    thread_id INTEGER,           -- the watch thread made for this member
    dm_ok INTEGER);              -- 1: the last DM arrived, 0: their DMs are closed, NULL: not tried
CREATE TABLE IF NOT EXISTS gifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, santa_id INTEGER NOT NULL UNIQUE,
    picks TEXT NOT NULL, note TEXT NOT NULL, state TEXT NOT NULL, current INTEGER NOT NULL DEFAULT 1);
"""
# A gift's state: queued (waiting for the owner to post it) -> delivered (in the thread) -> accepted
#                 or delivered -> exhausted (all seen) -> the Santa sends new picks, which are queued again


def key(text: str) -> str:
    """How names are compared: ignoring case, spacing and look-alike unicode forms."""
    return " ".join(unicodedata.normalize("NFKC", text or "").casefold().split())


def picks_of(gift) -> list:
    return json.loads(gift["picks"])


def parse_when(text: str, now: datetime) -> datetime:
    """'20:00' (the next time it is 20:00) or '24-12 20:00' (day-month), India time, as a UTC moment. Raises ValueError
    for anything else, including a date that has just passed."""
    local = now.astimezone(IST)
    date, _, clock = text.strip().rpartition(" ")
    try:
        hour, minute = (int(part) for part in clock.split(":"))
        if not date:
            moment = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
            moment += timedelta(days=int(moment <= local))
        else:
            day, month = (int(part) for part in date.split("-"))
            moment = datetime(local.year, month, day, hour, minute, tzinfo=IST)
            if moment <= local:                       # '02-01' typed in December means next January
                moment = moment.replace(year=local.year + 1)
    except OverflowError as e:
        raise ValueError(text) from e
    if moment - local > timedelta(days=180):
        raise ValueError(f"{text} has passed")
    return moment.astimezone(timezone.utc)


class Store:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._backed_up = self.conn.total_changes

    def close(self):
        self.conn.close()

    def _one(self, sql: str, *params):
        return self.conn.execute(sql, params).fetchone()

    def _all(self, sql: str, *params) -> list:
        return self.conn.execute(sql, params).fetchall()

    # ---- settings -----------------------------------------------------------------------------------------------------

    def get(self, name: str, default: str = "") -> str:
        row = self._one("SELECT value FROM meta WHERE key = ?", name)
        return row["value"] if row else default

    def set(self, name: str, value):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (name, str(value)))

    def phase(self) -> str:
        return self.get("phase", SIGNUP)

    def opened(self) -> bool:
        """Whether any watch thread has been posted: from then on the threads show who each codename is."""
        return bool(self.get("opened"))

    def mark_open(self):
        if not self.opened():
            self.set("opened", "yes")

    # ---- people -------------------------------------------------------------------------------------------------------

    def person(self, user_id: int):
        return self._one("SELECT * FROM people WHERE user_id = ?", user_id)

    def people(self) -> list:
        return self._all("SELECT * FROM people ORDER BY rowid")

    def register(self, user_id: int, name: str, codename: str, likes: str, dislikes: str, username: str = "") -> tuple:
        """Signs someone up, or edits their entry. Returns (error or None, whether they are new)."""
        if self.phase() != SIGNUP:
            return "Sign-ups are closed: matches are already out.", False
        codename = " ".join(codename.split())
        if len(codename) < 2:
            return "Pick a codename with at least 2 characters.", False
        if key(codename) in (key(name), key(username)):
            return "That's your own name, so it wouldn't be secret. Pick something else.", False
        if not likes.strip():
            return "Tell your Santa at least something you like.", False
        if self._one("SELECT 1 FROM people WHERE codename_key = ? AND user_id != ?", key(codename), user_id):
            return "That codename is taken. Try another one.", False
        new = self.person(user_id) is None
        with self.conn:
            self.conn.execute(
                "INSERT INTO people(user_id, name, codename, codename_key, likes, dislikes) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET name = excluded.name, codename = excluded.codename, "
                "codename_key = excluded.codename_key, likes = excluded.likes, dislikes = excluded.dislikes",
                (user_id, name, codename, key(codename), likes.strip(), dislikes.strip()),
            )
        return None, new

    def set_dm(self, user_id: int, ok: bool):
        with self.conn:
            self.conn.execute("UPDATE people SET dm_ok = ? WHERE user_id = ?", (int(ok), user_id))

    def unreachable(self) -> list:
        return self._all("SELECT * FROM people WHERE dm_ok = 0 ORDER BY name COLLATE NOCASE")

    def unconfirmed_dms(self) -> list:
        return self._all("SELECT * FROM people WHERE dm_ok IS NOT 1 ORDER BY rowid")

    def remove(self, user_id: int) -> bool:
        """Takes someone out, only while sign-ups are open (afterwards it would break the chain)."""
        if self.phase() != SIGNUP:
            return False
        with self.conn:
            return self.conn.execute("DELETE FROM people WHERE user_id = ?", (user_id,)).rowcount == 1

    # ---- matching ------------------------------------------------------------------------------------------------------

    def shuffle_problem(self) -> "str | None":
        if self.phase() != SIGNUP:
            return "The shuffle has already happened."
        count = len(self.people())
        if count < MIN_PEOPLE:
            return f"You need at least {MIN_PEOPLE} people signed up (there are {count})."
        return None

    def shuffle(self, rng: random.Random = None) -> "str | None":
        """Matches everyone in one random loop, so nobody draws themselves and no two people draw each other."""
        problem = self.shuffle_problem()
        if problem:
            return problem
        ids = [p["user_id"] for p in self.people()]
        (rng or random.SystemRandom()).shuffle(ids)
        with self.conn:
            self.conn.executemany(
                "UPDATE people SET recipient_id = ? WHERE user_id = ?", zip(ids[1:] + ids[:1], ids)
            )
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('phase', ?)", (GIFTING,))
        return None

    def match(self, santa_id: int):
        """The person this Santa is gifting, or None."""
        return self._one(
            "SELECT r.* FROM people s JOIN people r ON r.user_id = s.recipient_id WHERE s.user_id = ?", santa_id
        )

    # ---- gifts ---------------------------------------------------------------------------------------------------------

    def gift_from(self, santa_id: int):
        return self._one("SELECT * FROM gifts WHERE santa_id = ?", santa_id)

    def gift_to(self, recipient_id: int):
        """The posted gift for this person, or None while there is nothing they may see."""
        return self._one(
            "SELECT g.* FROM gifts g JOIN people s ON s.user_id = g.santa_id "
            "WHERE s.recipient_id = ? AND g.state != 'queued'", recipient_id
        )

    def recipient_of_gift(self, gift_id: int) -> "int | None":
        row = self._one(
            "SELECT s.recipient_id FROM gifts g JOIN people s ON s.user_id = g.santa_id WHERE g.id = ?", gift_id
        )
        return row["recipient_id"] if row else None

    def santa_of_gift(self, gift_id: int) -> "int | None":
        row = self._one("SELECT santa_id FROM gifts WHERE id = ?", gift_id)
        return row["santa_id"] if row else None

    def submit_problem(self, santa_id: int) -> "str | None":
        """Why this person can't send picks right now, or None if they can."""
        if self.phase() == SIGNUP:
            return "You can send a gift after the shuffle."
        if self.phase() == REVEALED:
            return "The event is over."
        if self.match(santa_id) is None:
            return "You're not part of this exchange."
        gift = self.gift_from(santa_id)
        if gift and gift["state"] in ("delivered", "accepted"):
            return "Your picks are already in their thread. You can send new ones if they've seen them all."
        return None

    def submit(self, santa_id: int, picks: list, note: str, guess_id: "int | None") -> "str | None":
        """Saves a Santa's picks (best first) and, until the threads open, their guess at who the codename is."""
        problem = self.submit_problem(santa_id)
        if problem:
            return problem
        picks = [p for p in (" ".join(p.split()) for p in picks) if p]
        if not MIN_PICKS <= len(picks) <= MAX_PICKS:
            return "Give three to five anime, one per line, best choice first."
        if len({key(p) for p in picks}) != len(picks):
            return "Each anime has to be different."
        if any(len(p) > 100 for p in picks):
            return "Keep each title to 100 characters."
        guessing = not self.opened()
        if guessing and (guess_id == santa_id or guess_id is None or self.person(guess_id) is None):
            return BAD_GUESS
        with self.conn:
            self.conn.execute("DELETE FROM gifts WHERE santa_id = ?", (santa_id,))     # a new id each time
            self.conn.execute("INSERT INTO gifts(santa_id, picks, note, state) VALUES (?, ?, ?, 'queued')",
                              (santa_id, json.dumps(picks), note.strip()))
            if guessing:
                self.conn.execute("UPDATE people SET guess_id = ? WHERE user_id = ?", (guess_id, santa_id))
        return None

    def ready(self) -> list:
        """Gifts waiting to be posted, ordered by the recipient's name (an order that says nothing about Santas)."""
        return self._all(
            "SELECT g.*, r.user_id AS recipient_id, r.name AS recipient_name, r.codename, r.thread_id FROM gifts g "
            "JOIN people s ON s.user_id = g.santa_id JOIN people r ON r.user_id = s.recipient_id "
            "WHERE g.state = 'queued' ORDER BY r.name COLLATE NOCASE, r.user_id"
        )

    def missing(self) -> list:
        """Santas who haven't sent anything."""
        return self._all(
            "SELECT * FROM people WHERE recipient_id IS NOT NULL AND user_id NOT IN (SELECT santa_id FROM gifts) "
            "ORDER BY name COLLATE NOCASE"
        )

    def exhausted(self) -> list:
        """Santas whose picks have all been seen and who haven't sent new ones."""
        return self._all(
            "SELECT p.* FROM people p JOIN gifts g ON g.santa_id = p.user_id WHERE g.state = 'exhausted' "
            "ORDER BY p.name COLLATE NOCASE"
        )

    def posted(self, gift_id: int, recipient_id: int, thread_id: int):
        with self.conn:
            self.conn.execute("UPDATE gifts SET state = 'delivered' WHERE id = ? AND state = 'queued'", (gift_id,))
            self.conn.execute("UPDATE people SET thread_id = ? WHERE user_id = ?", (thread_id, recipient_id))

    def _answer(self, recipient_id: int, gift_id: int, pick: int, change: str) -> bool:
        """Applies the recipient's answer, only if their gift is still showing exactly that pick."""
        with self.conn:
            return self.conn.execute(
                f"UPDATE gifts SET {change} WHERE id = ? AND current = ? AND state = 'delivered' "
                "AND santa_id IN (SELECT user_id FROM people WHERE recipient_id = ?)",
                (gift_id, pick, recipient_id),
            ).rowcount == 1

    def accept(self, recipient_id: int, gift_id: int, pick: int) -> bool:
        return self.phase() == GIFTING and self._answer(recipient_id, gift_id, pick, "state = 'accepted'")

    def reroll(self, recipient_id: int, gift_id: int, pick: int) -> "str | None":
        """'next' (another pick is showing), 'exhausted' (that was the last), or None (an out-of-date button)."""
        gift = self._one("SELECT * FROM gifts WHERE id = ?", gift_id)
        if self.phase() != GIFTING or gift is None:
            return None
        last = pick >= len(picks_of(gift))
        change = "state = 'exhausted'" if last else "current = current + 1"
        if not self._answer(recipient_id, gift_id, pick, change):
            return None
        return "exhausted" if last else "next"

    # ---- the end -------------------------------------------------------------------------------------------------------

    def guess_santa(self, recipient_id: int, guess_id: int) -> "str | None":
        if self.phase() == REVEALED:
            return "The event is over."
        person = self.person(recipient_id)
        if person is None or not person["thread_id"]:
            return "There's nothing to guess yet."
        if guess_id == recipient_id or self.person(guess_id) is None:
            return BAD_GUESS
        with self.conn:
            self.conn.execute("UPDATE people SET santa_guess_id = ? WHERE user_id = ?", (guess_id, recipient_id))
        return None

    def reveal_rows(self) -> list:
        return self._all(
            "SELECT s.user_id AS santa_id, s.name AS santa, r.user_id AS recipient_id, r.name AS recipient, "
            "r.codename, r.thread_id, s.guess_id, sg.name AS guess_name, r.santa_guess_id, "
            "rg.name AS santa_guess_name, g.picks, g.state, g.current "
            "FROM people s JOIN people r ON r.user_id = s.recipient_id "
            "LEFT JOIN people sg ON sg.user_id = s.guess_id LEFT JOIN people rg ON rg.user_id = r.santa_guess_id "
            "LEFT JOIN gifts g ON g.santa_id = s.user_id ORDER BY s.name COLLATE NOCASE"
        )

    def finish(self):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('phase', ?)", (REVEALED,))
            self.conn.execute("DELETE FROM meta WHERE key = 'deliver_at'")

    def reset(self):
        """Erases the event, its channels included. Gift ids keep counting, so old buttons stay dead."""
        with self.conn:
            self.conn.execute("DELETE FROM gifts")
            self.conn.execute("DELETE FROM people")
            self.conn.execute("DELETE FROM meta")

    # ---- backups -------------------------------------------------------------------------------------------------------

    def snapshot(self) -> bytes:
        fd, path = tempfile.mkstemp(suffix=".db", dir=os.path.dirname(os.path.abspath(self.path)))
        os.close(fd)
        try:
            with contextlib.closing(sqlite3.connect(path)) as copy:
                self.conn.backup(copy)
            with open(path, "rb") as f:
                return f.read()
        finally:
            os.remove(path)

    def dirty(self) -> bool:
        return self.conn.total_changes != self._backed_up

    def mark_backed_up(self):
        self._backed_up = self.conn.total_changes
