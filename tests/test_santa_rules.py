"""The rules of the exchange, straight against the database."""
import json
import random
import sqlite3
from datetime import datetime, timezone

import pytest

import santa_db as db


@pytest.fixture
def store(tmp_path):
    return db.Store(str(tmp_path / "santa.db"))


def join(store, count):
    for n in range(1, count + 1):
        assert store.register(n, f"user{n}", f"Elf {n}", "", "likes", "dislikes", top10="ten") == (None, True)


def shuffled(store, count=4):
    join(store, count)
    assert store.shuffle(random.Random(1)) is None
    return {p["user_id"]: p["recipient_id"] for p in store.people()}


def post_all(store):
    """What the bot does when the owner opens the threads."""
    for item in store.roster():
        store.delivered(item["recipient_id"], 1000 + item["recipient_id"])
    store.mark_open()


def test_registering_again_edits_and_aliases_are_unique_and_not_your_own_name(store):
    join(store, 1)
    assert store.register(1, "user1", "Snow Fox", "", "new", "", top10="ten") == (None, False)
    assert store.person(1)["codename"] == "Snow Fox" and len(store.people()) == 1
    error, new = store.register(2, "user2", "  snow   FOX ", "", "x", "", top10="ten")
    assert "taken" in error and not new
    assert "your own name" in store.register(2, "user2", "User2", "", "x", "")[0]
    assert store.register(3, "user3", "   ", "", "x", "")[0] and store.person(3) is None


@pytest.mark.parametrize("typed, saved", [
    ("", ""),
    ("   ", ""),
    ("https://anilist.co/user/Snow_Fox/", "https://anilist.co/user/Snow_Fox/"),
    ("anilist.co/user/fox", "https://anilist.co/user/fox"),
    ("http://www.myanimelist.net/animelist/fox?status=2", "https://myanimelist.net/animelist/fox?status=2"),
    ("HTTPS://MyAnimeList.net/profile/Fox", "https://myanimelist.net/profile/Fox"),
])
def test_an_anime_list_link_is_kept_in_one_form(store, typed, saved):
    assert store.register(1, "user1", "Elf", typed, "likes", "", top10="ten") == (None, True)
    assert store.person(1)["link"] == saved


@pytest.mark.parametrize("typed", [
    "https://evil.example/anilist.co/user/x",
    "https://anilist.co.evil.example/user/x",
    "https://anilist.co@evil.example/user/x",
    "https://evil.example\\@anilist.co/user/x",
    "https://anilist.co/user/x https://evil.example",
    "javascript:alert(1)",
    "[click](https://evil.example)",
    "https://anilist.co/x)[click](https://evil.example",
    "https://anilist.co/",
    "fox",
    "https://anilist.co/user/" + "x" * 200,
])
def test_only_anilist_and_myanimelist_links_reach_a_santa(store, typed):
    error, new = store.register(1, "user1", "Elf", typed, "likes", "")
    assert "AniList" in error and not new and store.person(1) is None


def test_without_a_list_link_the_top_ten_is_needed_instead(store):
    for blank in ("", "  \n "):
        error, new = store.register(1, "user1", "Elf", "", "likes", "", top10=blank)
        assert "top 10" in error and not new and store.person(1) is None
    assert store.register(1, "user1", "Elf", "", "likes", "", top10=" 1. Mushishi\n2. Nana ") == (None, True)
    assert store.person(1)["top10"] == "1. Mushishi\n2. Nana"
    assert store.register(2, "user2", "Fox", "anilist.co/user/fox", "likes", "") == (None, True), "a link is enough"
    assert store.person(2)["top10"] == ""
    assert store.register(2, "user2", "Fox", "", "likes", "", top10="Monster") == (None, False)
    assert (store.person(2)["link"], store.person(2)["top10"]) == ("", "Monster"), "editing swaps one for the other"


def test_shuffle_needs_three_and_makes_one_loop_with_no_self_draws(store, tmp_path):
    join(store, 2)
    assert "at least 3" in store.shuffle()
    for seed in range(200):
        s = db.Store(str(tmp_path / f"{seed}.db"))
        size = 3 + seed % 6
        join(s, size)
        assert s.shuffle(random.Random(seed)) is None
        pairs = {p["user_id"]: p["recipient_id"] for p in s.people()}
        seen, at = [], 1
        while at not in seen:
            seen.append(at)
            at = pairs[at]
        assert len(seen) == size and all(a != b and pairs[b] != a for a, b in pairs.items())


def test_shuffle_closes_sign_ups_and_happens_once(store):
    shuffled(store)
    assert store.phase() == "gifting"
    assert "closed" in store.register(9, "late", "Late Elf", "", "x", "")[0]
    assert store.shuffle() and store.remove(1) is False


def test_a_gift_is_one_anime(store):
    join(store, 4)
    assert "after the shuffle" in store.submit(1, "Frieren", "")
    store.shuffle(random.Random(1))
    assert "not part" in store.submit(99, "Frieren", "")
    for bad in ("", "   ", "\n", "x" * 101):
        assert store.submit(1, bad, ""), repr(bad)
    assert store.gift_from(1) is None
    assert store.submit(1, "  Mob   Psycho\n100 ", " hi ") is None
    gift = store.gift_from(1)
    assert (gift["anime"], gift["note"], gift["state"], gift["rating"]) == ("Mob Psycho 100", "hi", "queued", None)


def test_a_gift_can_change_until_it_is_posted(store):
    pairs = shuffled(store)
    store.submit(1, "Frieren", "")
    assert store.submit(1, "Nana", "note") is None
    assert store.gift_to(pairs[1]) is None, "a waiting gift is invisible to the receiver"
    assert [(r["recipient_id"], r["anime"], r["alias"]) for r in store.ready()] == [(pairs[1], "Nana", "Elf 1")]
    assert {p["user_id"] for p in store.missing()} == {2, 3, 4}
    post_all(store)
    assert store.opened() and store.ready() == []
    assert store.gift_to(pairs[1])["anime"] == "Nana"
    assert "already in their thread" in store.submit(1, "Frieren", "")
    assert store.submit(2, "Frieren", "") is None, "a late Santa can still send one"
    assert [r["recipient_id"] for r in store.ready()] == [pairs[2]]


def test_the_roster_has_everyone_in_name_order_with_or_without_a_gift(store):
    pairs = shuffled(store, 6)
    store.submit(3, "Frieren", "")
    roster = store.roster()
    assert [r["recipient_name"] for r in roster] == [f"user{n}" for n in range(1, 7)], "an order that says nothing"
    with_gift = [r for r in roster if r["anime"]]
    assert [(r["recipient_id"], r["alias"], r["state"]) for r in with_gift] == [(pairs[3], "Elf 3", "queued")]
    assert store.incoming(pairs[3])["anime"] == "Frieren" and store.incoming(99) is None


def test_opening_a_thread_without_a_gift_keeps_the_gift_to_come(store):
    pairs = shuffled(store)
    post_all(store)
    assert all(p["thread_id"] == 1000 + p["user_id"] for p in store.people()) and store.gift_to(pairs[1]) is None
    assert store.submit(1, "Frieren", "") is None
    assert [r["thread_id"] for r in store.ready()] == [1000 + pairs[1]]


def test_the_receiver_rates_a_posted_gift_from_one_to_ten(store):
    pairs = shuffled(store)
    receiver = pairs[1]
    store.submit(1, "Frieren", "")
    assert "yet" in store.rate(receiver, 8), "not before it is posted"
    post_all(store)
    for bad in (0, 11, -1):
        assert "1 to 10" in store.rate(receiver, bad)
    assert store.rate(receiver, 7) is None and store.rate(receiver, 9) is None
    assert store.gift_to(receiver)["rating"] == 9
    assert [p["user_id"] for p in store.unrated()] == []
    store.submit(2, "Nana", "")
    post_all(store)
    assert [p["user_id"] for p in store.unrated()] == [pairs[2]]
    store.finish()
    assert "over" in store.rate(receiver, 1) and store.gift_to(receiver)["rating"] == 9


def test_the_receiver_guesses_their_santa_until_the_reveal(store):
    shuffled(store)
    assert "yet" in store.guess_santa(1, 2), "not before their thread exists"
    post_all(store)
    assert "Guess" in store.guess_santa(1, 1) and "Guess" in store.guess_santa(1, 99)
    assert store.guess_santa(1, 2) is None and store.guess_santa(1, 3) is None
    assert store.person(1)["santa_guess_id"] == 3
    store.finish()
    assert "over" in store.guess_santa(1, 2)


def test_santas_score_the_rating_and_receivers_score_a_right_guess(store):
    pairs = shuffled(store)                         # one loop of four
    santa_of = {r: s for s, r in pairs.items()}
    store.submit(1, "Frieren", "")
    store.submit(2, "Nana", "")                     # posted but never rated
    post_all(store)
    store.submit(3, "Pluto", "")                    # never posted
    store.rate(pairs[1], 8)
    store.guess_santa(1, santa_of[1])               # right
    store.guess_santa(2, next(u for u in pairs if u not in (2, santa_of[2])))    # wrong
    rows = store.reveal_rows()
    totals = db.points(rows)
    expected = {u: 0 for u in pairs}
    expected[1] += 8 + db.GUESS_POINTS
    assert totals == expected
    row = next(r for r in rows if r["santa_id"] == 1)
    assert (row["alias"], row["recipient_id"], row["anime"], row["rating"]) == ("Elf 1", pairs[1], "Frieren", 8)


def test_reset_empties_everything(store):
    shuffled(store)
    store.submit(1, "Frieren", "")
    store.set("deliver_at", "2026-12-24T14:30:00+00:00")
    store.set("forum_id", 55)
    post_all(store)
    store.reset()
    assert store.phase() == "signup" and store.people() == [] and store.gift_from(1) is None
    assert not store.opened() and store.get("deliver_at") == "" and store.get("forum_id") == "", "channels are chosen again"


def test_who_can_be_dmed_is_remembered(store):
    join(store, 3)
    assert store.unreachable() == [] and len(store.unconfirmed_dms()) == 3
    store.set_dm(1, True)
    store.set_dm(2, False)
    store.set_dm(99, False)
    assert [p["user_id"] for p in store.unreachable()] == [2]
    assert [p["user_id"] for p in store.unconfirmed_dms()] == [2, 3]
    store.register(2, "user2", "Elf 2", "", "new", "", top10="ten")
    assert [p["user_id"] for p in store.unreachable()] == [2], "editing a sign-up forgets nothing"


def test_changes_are_noticed_for_the_backup(store):
    assert not store.dirty()
    join(store, 1)
    assert store.dirty()
    store.mark_backed_up()
    assert not store.dirty()


# ---- backups and restoring ---------------------------------------------------------------------------------------------

def test_a_backup_opens_as_the_same_event(store, tmp_path):
    pairs = shuffled(store)
    store.submit(1, "Frieren", "")
    copy = tmp_path / "copy.db"
    copy.write_bytes(store.snapshot())
    restored = db.Store(str(copy))
    assert restored.phase() == "gifting" and len(restored.people()) == 4
    assert restored.gift_from(1)["anime"] == "Frieren" and restored.match(1)["user_id"] == pairs[1]


def test_restoring_brings_back_exactly_what_was_saved_and_survives_a_reopen(store):
    pairs = shuffled(store)
    store.submit(1, "Frieren", "")
    store.set("forum_id", 55)
    saved = store.snapshot()
    assert db.inspect(saved) == {"people": 4, "phase": "gifting"}
    store.reset()
    store.register(77, "other", "Other Elf", "", "x", "", top10="ten")
    store.mark_backed_up()
    store.restore(saved)
    assert store.dirty(), "the restored event is backed up again"
    assert store.person(77) is None and store.match(1)["user_id"] == pairs[1]
    assert store.gift_from(1)["anime"] == "Frieren" and store.get("forum_id") == "55"
    path = store.path
    store.close()
    assert db.Store(path).gift_from(1)["anime"] == "Frieren"


def _other_database(tmp_path) -> bytes:
    path = tmp_path / "other.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE weeks (week_id TEXT)")
    conn.commit()
    conn.close()
    return path.read_bytes()


def test_a_file_that_is_not_a_santa_backup_changes_nothing(store, tmp_path):
    join(store, 3)
    broken = store.snapshot()[:700]
    for bad in (b"", b"this is not a database" * 100, _other_database(tmp_path), broken):
        with pytest.raises(db.InvalidBackup):
            db.inspect(bad)
        with pytest.raises(db.InvalidBackup):
            store.restore(bad)
    assert len(store.people()) == 3


# ---- carrying over the first version's database ------------------------------------------------------------------------

FIRST_VERSION = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE people (
    user_id INTEGER PRIMARY KEY, name TEXT NOT NULL, codename TEXT NOT NULL, codename_key TEXT NOT NULL UNIQUE,
    likes TEXT NOT NULL, dislikes TEXT NOT NULL, recipient_id INTEGER UNIQUE, guess_id INTEGER,
    santa_guess_id INTEGER, thread_id INTEGER, dm_ok INTEGER);
CREATE TABLE gifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, santa_id INTEGER NOT NULL UNIQUE,
    picks TEXT NOT NULL, note TEXT NOT NULL, state TEXT NOT NULL, current INTEGER NOT NULL DEFAULT 1);
"""


def first_version(path):
    """An event half way through, as the first version left it: 1->2->3->4->5->1, four gifts in every state."""
    conn = sqlite3.connect(path)
    conn.executescript(FIRST_VERSION)
    conn.executemany("INSERT INTO meta VALUES (?, ?)", [
        ("phase", "gifting"), ("opened", "yes"), ("hub_channel_id", "11"), ("hub_message_id", "12"), ("forum_id", "13")])
    for n in range(1, 6):
        thread = 100 + n if n in (2, 3, 4) else None
        conn.execute("INSERT INTO people VALUES (?, ?, ?, ?, 'likes', '', ?, 1, ?, ?, 1)",
                     (n, f"user{n}", f"Elf {n}", f"elf {n}", n % 5 + 1, 1 if n == 2 else None, thread))
    for santa, state, current in ((1, "delivered", 2), (2, "accepted", 3), (3, "exhausted", 3), (4, "queued", 1)):
        conn.execute("INSERT INTO gifts(santa_id, picks, note, state, current) VALUES (?, ?, 'hi', ?, ?)",
                     (santa, json.dumps([f"A{santa}", f"B{santa}", f"C{santa}"]), state, current))
    conn.commit()
    conn.close()


def check_carried_over(store):
    assert store.phase() == "gifting" and store.opened() and len(store.people()) == 5
    assert (store.get("hub_channel_id"), store.get("hub_message_id"), store.get("forum_id")) == ("11", "12", "13")
    assert [p["recipient_id"] for p in store.people()] == [2, 3, 4, 5, 1]
    assert store.person(2)["santa_guess_id"] == 1 and store.person(3)["thread_id"] == 103
    assert all(p["link"] == "" and p["top10"] == "" for p in store.people())
    gifts = {s: store.gift_from(s) for s in range(1, 6)}
    # the pick that was showing is kept, and waits to be posted again with the new buttons
    assert [(s, g["anime"], g["state"], g["note"]) for s, g in gifts.items() if g] == [
        (1, "B1", "queued", "hi"), (2, "C2", "queued", "hi"), (4, "A4", "queued", "hi")]
    assert {p["user_id"] for p in store.missing()} == {3, 5}, "the Santa whose picks were all seen sends a new one"


def test_the_current_database_carries_on_and_a_copy_is_kept(tmp_path):
    path = tmp_path / "santa.db"
    first_version(path)
    before = path.read_bytes()
    store = db.Store(str(path))
    check_carried_over(store)
    assert store.upgraded and store.dirty(), "backed up again in the new shape"
    kept = sqlite3.connect(tmp_path / "santa-before-update.db")
    assert kept.execute("SELECT count(*) FROM gifts").fetchone()[0] == 4 and before
    assert kept.execute("SELECT picks FROM gifts WHERE santa_id = 3").fetchone()
    kept.close()

    assert store.submit(3, "Pluto", "") is None
    store.delivered(2, 102)
    assert store.rate(2, 8) is None
    assert store.register(9, "late", "Late", "", "x", "")[0], "still closed"
    store.close()
    again = db.Store(str(path))
    assert not again.upgraded and again.gift_from(1)["rating"] == 8


def test_a_backup_from_the_first_version_can_be_restored(store, tmp_path):
    path = tmp_path / "old.db"
    first_version(path)
    data = path.read_bytes()
    assert db.inspect(data) == {"people": 5, "phase": "gifting"}
    join(store, 3)
    store.restore(data)
    check_carried_over(store)


def test_a_database_that_cannot_be_carried_over_is_left_as_it_was(tmp_path):
    path = tmp_path / "santa.db"
    first_version(path)
    conn = sqlite3.connect(path)
    conn.execute("UPDATE gifts SET picks = 'not json' WHERE santa_id = 4")
    conn.commit()
    conn.close()
    with pytest.raises(sqlite3.DatabaseError):
        db.Store(str(path))
    conn = sqlite3.connect(path)
    assert [r[1] for r in conn.execute("PRAGMA table_info(gifts)")][2] == "picks"
    assert conn.execute("SELECT count(*) FROM gifts").fetchone()[0] == 4
    conn.close()


def utc(month, day, hour, minute=0, year=2026):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def test_times_are_typed_in_india_time():
    now = utc(12, 1, 10)                                                    # 15:30 in India
    assert db.parse_when("20:00", now) == utc(12, 1, 14, 30)
    assert db.parse_when("15:00", now) == utc(12, 2, 9, 30), "already past today, so tomorrow"
    assert db.parse_when(" 24-12  20:00 ", now) == utc(12, 24, 14, 30)
    assert db.parse_when("02-01 20:00", utc(12, 31, 10)) == utc(1, 2, 14, 30, year=2027)
    for bad in ("", "20", "25:00", "noon", "31-02 10:00", "30-11 20:00", "24-12-2026 20:00", "99999999999999999999:00"):
        with pytest.raises(ValueError):
            db.parse_when(bad, now)
