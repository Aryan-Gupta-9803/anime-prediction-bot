"""Everything Secret Santa stores, and every rule about what may happen when. It has its own file (DATA_DIR/santa.db),
apart from the prediction data: it holds the secret matches, so it never goes to the backup channel.

Sign-ups (each with a secret alias) -> shuffle (a Santa sees who they gift) -> Santas send one anime -> the owner posts
it, signed with the alias, into the receiver's forum thread -> receivers rate it and guess their Santa -> reveal.

shortcut: SQLite is called straight from the event loop. Each call takes well under a millisecond for one server's
event, and it means two button presses can never interleave. Move to a thread if that ever stops being true.
"""
import contextlib
import json
import os
import random
import re
import sqlite3
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone

SIGNUP, GIFTING, REVEALED = "signup", "gifting", "revealed"
MIN_PEOPLE = 3          # with two, each would be gifting the other and there's nothing to guess
GUESS_POINTS = 5        # for a receiver who guesses their Santa; a Santa earns the rating their anime was given
MAX_RATING = 10
IST = timezone(timedelta(hours=5, minutes=30))      # posting times are typed in India time
BAD_GUESS = "Guess someone else who has signed up for the exchange."
BAD_LINK = ("That isn't an AniList or MyAnimeList link. Paste one like `https://anilist.co/user/yourname`, or leave "
            "the box empty and list your top 10 anime.")
NO_LIST = "No AniList or MyAnimeList? Leave the link empty and list your top 10 anime instead."
# A Santa clicks this, so nothing but those two sites gets through: no "@", backslash or space.
LINK = re.compile(r"(?:https?://)?(?:www\.)?(anilist\.co|myanimelist\.net)(/[A-Za-z0-9_.\-/?=&%#]+)", re.IGNORECASE)

GIFTS = """
CREATE TABLE IF NOT EXISTS gifts (
    santa_id INTEGER PRIMARY KEY, anime TEXT NOT NULL, note TEXT NOT NULL,
    state TEXT NOT NULL,         -- queued (waiting for the owner to post it) -> delivered (in the thread)
    rating INTEGER,              -- 1 to 10, given by the receiver
    by_host INTEGER NOT NULL DEFAULT 0,    -- 1: the owner picked it for a Santa who hadn't; it earns no points
    reroll INTEGER NOT NULL DEFAULT 0);    -- 1: they've seen it; stays until the replacement is in the thread
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS people (
    user_id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    codename TEXT NOT NULL, codename_key TEXT NOT NULL UNIQUE,      -- the alias their gift is signed with
    likes TEXT NOT NULL, dislikes TEXT NOT NULL, link TEXT NOT NULL DEFAULT '', recipient_id INTEGER UNIQUE,
    santa_guess_id INTEGER,      -- who this member thinks their Santa is
    thread_id INTEGER,           -- the watch thread made for this member
    dm_ok INTEGER,               -- 1: the last DM arrived, 0: their DMs are closed, NULL: not tried
    top10 TEXT NOT NULL DEFAULT '');    -- for someone with no anime list link
""" + GIFTS
# everyone, with the gift on its way to them (if any)
ROSTER = (
    "SELECT r.user_id AS recipient_id, r.name AS recipient_name, r.thread_id, s.user_id AS santa_id, "
    "s.codename AS alias, g.anime, g.note, g.state, g.rating, g.by_host, g.reroll FROM people s "
    "JOIN people r ON r.user_id = s.recipient_id LEFT JOIN gifts g ON g.santa_id = s.user_id "
)


class InvalidBackup(Exception):
    """A file that can't be restored. The message is written for the owner."""


def key(text: str) -> str:
    """How names are compared: ignoring case, spacing and look-alike unicode forms."""
    return " ".join(unicodedata.normalize("NFKC", text or "").casefold().split())


def clean_link(text: str) -> "str | None":
    """An AniList or MyAnimeList address in one form, '' for an empty box, None for anything else."""
    text = (text or "").strip()
    if not text:
        return ""
    found = LINK.fullmatch(text)
    return f"https://{found[1].lower()}{found[2]}" if found and len(text) <= 200 else None


def points(rows: list) -> dict:
    """{member: points} from reveal_rows()."""
    totals = {r["santa_id"]: 0 for r in rows}
    for r in rows:
        totals[r["santa_id"]] += 0 if r["by_host"] else r["rating"] or 0
        if r["santa_guess_id"] == r["santa_id"]:
            totals[r["recipient_id"]] += GUESS_POINTS
    return totals


def _columns(conn, table: str) -> set:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _upgrade(conn):
    """Carries the first version's database (three to five picks per gift) over to this one, or leaves it untouched. The
    pick that was showing is kept, and waits to be posted again so its thread gets the new buttons. A gift whose picks
    were all seen is dropped: that Santa sends a new one."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("ALTER TABLE people ADD COLUMN link TEXT NOT NULL DEFAULT ''")
        conn.execute("ALTER TABLE gifts RENAME TO first_gifts")
        conn.execute(GIFTS)
        rows = conn.execute("SELECT santa_id, picks, note, state, current FROM first_gifts").fetchall()
        for santa_id, picks, note, state, current in rows:
            if state == "exhausted":
                continue
            titles = json.loads(picks)
            conn.execute("INSERT INTO gifts(santa_id, anime, note, state) VALUES (?, ?, ?, 'queued')",
                         (santa_id, titles[min(current, len(titles)) - 1], note))
        conn.execute("DROP TABLE first_gifts")
        conn.commit()
    except (ValueError, LookupError, TypeError) as e:
        conn.rollback()
        raise sqlite3.DatabaseError(f"a saved gift can't be read: {e}") from e
    except BaseException:
        conn.rollback()
        raise


def _add_columns(conn):
    """Adds what later versions introduced. Older code ignores these, so going back needs no repair."""
    for table, column, kind in (("gifts", "by_host", "INTEGER NOT NULL DEFAULT 0"),
                                ("gifts", "reroll", "INTEGER NOT NULL DEFAULT 0"),
                                ("people", "top10", "TEXT NOT NULL DEFAULT ''")):
        if column not in _columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    conn.commit()


@contextlib.contextmanager
def _opened_backup(data: bytes):
    """A checked copy of a backup file, in this version's shape. Raises InvalidBackup for anything else."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "backup.db")
        with open(path, "wb") as f:
            f.write(data)
        with contextlib.closing(sqlite3.connect(path)) as conn:
            try:
                needed = {"user_id", "name", "codename", "codename_key", "likes", "dislikes", "recipient_id",
                          "santa_guess_id", "thread_id", "dm_ok"}
                if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise InvalidBackup("the file is damaged")
                if not (needed <= _columns(conn, "people") and {"key", "value"} <= _columns(conn, "meta")
                        and "santa_id" in _columns(conn, "gifts")):
                    raise InvalidBackup("it isn't a Secret Santa backup")
                if "picks" in _columns(conn, "gifts"):
                    _upgrade(conn)
                _add_columns(conn)
            except sqlite3.Error as e:
                raise InvalidBackup("it isn't a Secret Santa backup, or it is damaged") from e
            yield conn


def inspect(data: bytes) -> dict:
    """What a backup holds, without touching anything."""
    with _opened_backup(data) as conn:
        phase = conn.execute("SELECT value FROM meta WHERE key = 'phase'").fetchone()
        return {"people": conn.execute("SELECT count(*) FROM people").fetchone()[0],
                "phase": phase[0] if phase else SIGNUP}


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
        self.upgraded = "picks" in _columns(self.conn, "gifts")
        if self.upgraded:               # keep the old file's contents before changing its shape
            kept = os.path.join(os.path.dirname(os.path.abspath(path)), "santa-before-update.db")
            with contextlib.closing(sqlite3.connect(kept)) as copy:
                self.conn.backup(copy)
            _upgrade(self.conn)
        self.conn.executescript(SCHEMA)
        _add_columns(self.conn)
        self._backed_up = -1 if self.upgraded else self.conn.total_changes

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
        """Whether any watch thread has been posted: from then on the forum can't change."""
        return bool(self.get("opened"))

    def mark_open(self):
        if not self.opened():
            self.set("opened", "yes")

    # ---- people -------------------------------------------------------------------------------------------------------

    def person(self, user_id: int):
        return self._one("SELECT * FROM people WHERE user_id = ?", user_id)

    def people(self) -> list:
        return self._all("SELECT * FROM people ORDER BY rowid")

    def register(self, user_id: int, name: str, codename: str, link: str, likes: str, dislikes: str,
                 username: str = "", top10: str = "") -> tuple:
        """Signs someone up, or edits their entry. Returns (error or None, whether they are new)."""
        if self.phase() != SIGNUP:
            return "Sign-ups are closed: matches are already out.", False
        codename = " ".join(codename.split())
        if len(codename) < 2:
            return "Pick an alias with at least 2 characters.", False
        if key(codename) in (key(name), key(username)):
            return "That's your own name, so it wouldn't be secret. Pick something else.", False
        link = clean_link(link)
        if link is None:
            return BAD_LINK, False
        if not link and not top10.strip():
            return NO_LIST, False
        if not likes.strip():
            return "Tell your Santa at least something you like.", False
        if self._one("SELECT 1 FROM people WHERE codename_key = ? AND user_id != ?", key(codename), user_id):
            return "That alias is taken. Try another one.", False
        new = self.person(user_id) is None
        with self.conn:
            self.conn.execute(
                "INSERT INTO people(user_id, name, codename, codename_key, link, top10, likes, dislikes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET name = excluded.name, "
                "codename = excluded.codename, codename_key = excluded.codename_key, link = excluded.link, "
                "top10 = excluded.top10, likes = excluded.likes, dislikes = excluded.dislikes",
                (user_id, name, codename, key(codename), link, top10.strip(), likes.strip(), dislikes.strip()),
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
            "WHERE s.recipient_id = ? AND g.state = 'delivered'", recipient_id
        )

    def submit_problem(self, santa_id: int) -> "str | None":
        """Why this person can't send a gift right now, or None if they can."""
        if self.phase() == SIGNUP:
            return "You can send a gift after the shuffle."
        if self.phase() == REVEALED:
            return "The event is over."
        if self.match(santa_id) is None:
            return "You're not part of this exchange."
        gift = self.gift_from(santa_id)
        if gift and gift["state"] == "delivered" and not gift["reroll"]:
            if gift["by_host"]:
                return "The host stepped in, and that anime is already in their thread."
            return "Your gift is already in their thread."
        return None

    def submit(self, santa_id: int, anime: str, note: str) -> "str | None":
        """Saves a Santa's gift, replacing one that hasn't been posted."""
        problem = self.submit_problem(santa_id)
        if problem:
            return problem
        return self._save_gift(santa_id, anime, note, by_host=False)

    def stand_in(self, recipient_id: int, anime: str, note: str) -> "str | None":
        """The owner's pick for someone whose Santa hasn't sent one. It can be changed until it is posted, and the
        Santa's own gift replaces it until then."""
        if self.phase() != GIFTING:
            return "You can step in after the shuffle and before the reveal."
        santa = self._one("SELECT user_id FROM people WHERE recipient_id = ?", recipient_id)
        if santa is None:
            return "That person isn't part of this exchange."
        gift = self.gift_from(santa["user_id"])
        if gift and gift["state"] == "delivered" and not gift["reroll"]:
            return "They already have an anime in their thread."
        if gift and gift["state"] == "queued" and not gift["by_host"]:
            return "Their Santa has sent one, which is waiting: press **Post Now**."
        return self._save_gift(santa["user_id"], anime, note, by_host=True)

    def _save_gift(self, santa_id: int, anime: str, note: str, by_host: bool) -> "str | None":
        anime = " ".join(anime.split())
        if not 1 <= len(anime) <= 100:
            return "Name one anime, in up to 100 characters."
        old = self.gift_from(santa_id)
        reroll = bool(old and old["reroll"])
        if reroll and old["state"] == "delivered" and key(anime) == key(old["anime"]):
            return "They've already seen that one. Pick a different anime."
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO gifts(santa_id, anime, note, state, by_host, reroll) "
                "VALUES (?, ?, ?, 'queued', ?, ?)",
                (santa_id, anime, note.strip(), int(by_host), int(reroll)),
            )
        return None

    def reroll(self, recipient_id: int) -> "str | None":
        """They've already seen the anime in their thread: lets a different one be sent in its place."""
        # shortcut: no undo; a Santa who ignores it leaves the old post and rating as they were.
        if self.phase() != GIFTING:
            return "You can reroll after the shuffle and before the reveal."
        item = self.incoming(recipient_id)
        if item is None or item["state"] != "delivered":
            if item and item["reroll"]:
                return "A new one is already waiting: press **Post Now**."
            return "There's nothing to reroll: no anime is in their thread yet."
        with self.conn:
            self.conn.execute("UPDATE gifts SET reroll = 1 WHERE santa_id = ?", (item["santa_id"],))
        return None

    def rerolling(self) -> list:
        """Roster rows where a replacement has been asked for and not sent yet."""
        return [row for row in self.roster() if row["reroll"] and row["state"] == "delivered"]

    # ---- the threads ---------------------------------------------------------------------------------------------------

    def roster(self) -> list:
        """Everyone with the gift coming to them, ordered by their name (an order that says nothing about Santas)."""
        return self._all(ROSTER + "ORDER BY r.name COLLATE NOCASE, r.user_id")

    def incoming(self, recipient_id: int):
        """One roster() row, or None."""
        return self._one(ROSTER + "WHERE r.user_id = ?", recipient_id)

    def ready(self) -> list:
        """Roster rows whose gift is waiting to be posted."""
        return [row for row in self.roster() if row["state"] == "queued"]

    def missing(self) -> list:
        """Santas who haven't sent anything."""
        return self._all(
            "SELECT * FROM people WHERE recipient_id IS NOT NULL AND user_id NOT IN (SELECT santa_id FROM gifts) "
            "ORDER BY name COLLATE NOCASE"
        )

    def uncovered(self) -> list:
        """Receivers whose Santa hasn't sent anything and whom the owner hasn't covered."""
        return self._all(
            "SELECT r.* FROM people s JOIN people r ON r.user_id = s.recipient_id "
            "WHERE s.user_id NOT IN (SELECT santa_id FROM gifts) ORDER BY r.name COLLATE NOCASE"
        )

    def unrated(self) -> list:
        """Receivers who have their Santa's gift and haven't rated it (the owner's picks carry no points)."""
        return self._all(
            "SELECT r.* FROM people s JOIN people r ON r.user_id = s.recipient_id JOIN gifts g ON g.santa_id = s.user_id "
            "WHERE g.state = 'delivered' AND g.rating IS NULL AND g.by_host = 0 AND g.reroll = 0 "
            "ORDER BY r.name COLLATE NOCASE"
        )

    def delivered(self, recipient_id: int, thread_id: int):
        """This person's thread now shows whatever gift was waiting for them."""
        with self.conn:
            self.conn.execute("UPDATE people SET thread_id = ? WHERE user_id = ?", (thread_id, recipient_id))
            self.conn.execute(
                "UPDATE gifts SET state = 'delivered', reroll = 0 WHERE state = 'queued' AND santa_id IN "
                "(SELECT user_id FROM people WHERE recipient_id = ?)", (recipient_id,)
            )

    def rate(self, recipient_id: int, rating: int) -> "str | None":
        if self.phase() == REVEALED:
            return "The event is over."
        gift = self.gift_to(recipient_id)
        if gift is None:
            return "There's nothing to rate yet."
        if not 1 <= rating <= MAX_RATING:
            return f"Rate it from 1 to {MAX_RATING}."
        with self.conn:
            self.conn.execute("UPDATE gifts SET rating = ? WHERE santa_id = ?", (rating, gift["santa_id"]))
        return None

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
            "SELECT s.user_id AS santa_id, s.name AS santa, s.codename AS alias, r.user_id AS recipient_id, "
            "r.name AS recipient, r.thread_id, r.santa_guess_id, rg.name AS santa_guess_name, g.anime, g.state, g.rating, "
            "g.by_host "
            "FROM people s JOIN people r ON r.user_id = s.recipient_id "
            "LEFT JOIN people rg ON rg.user_id = r.santa_guess_id "
            "LEFT JOIN gifts g ON g.santa_id = s.user_id ORDER BY s.name COLLATE NOCASE"
        )

    def finish(self):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('phase', ?)", (REVEALED,))
            self.conn.execute("DELETE FROM meta WHERE key = 'deliver_at'")

    def reset(self):
        """Erases the event, its channels included."""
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

    def restore(self, data: bytes):
        """Replaces everything with a backup file. Raises InvalidBackup, changing nothing, if it can't be used."""
        with _opened_backup(data) as copy:
            copy.backup(self.conn)
        self._backed_up = -1                    # whatever came back is backed up again

    def dirty(self) -> bool:
        return self.conn.total_changes != self._backed_up

    def mark_backed_up(self):
        self._backed_up = self.conn.total_changes
