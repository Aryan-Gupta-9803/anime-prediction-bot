"""The rules of the exchange, straight against the database."""
import random
from datetime import datetime, timezone

import pytest

import santa_db as db

PICKS = ["Frieren", "Bleach", "Mob Psycho 100"]


@pytest.fixture
def store(tmp_path):
    return db.Store(str(tmp_path / "santa.db"))


def join(store, count):
    for n in range(1, count + 1):
        assert store.register(n, f"user{n}", f"Elf {n}", "likes", "dislikes") == (None, True)


def shuffled(store, count=4):
    join(store, count)
    assert store.shuffle(random.Random(1)) is None
    return {p["user_id"]: p["recipient_id"] for p in store.people()}


def post_all(store):
    """What the bot does when the owner opens the threads."""
    for item in store.ready():
        store.posted(item["id"], item["recipient_id"], 1000 + item["recipient_id"])
    store.mark_open()


def test_registering_again_edits_and_codenames_are_unique_and_not_your_own_name(store):
    join(store, 1)
    assert store.register(1, "user1", "Snow Fox", "new", "") == (None, False)
    assert store.person(1)["codename"] == "Snow Fox" and len(store.people()) == 1
    error, new = store.register(2, "user2", "  snow   FOX ", "x", "")
    assert "taken" in error and not new
    assert "your own name" in store.register(2, "user2", "User2", "x", "")[0]
    assert store.register(3, "user3", "   ", "x", "")[0] and store.person(3) is None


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
    assert "closed" in store.register(9, "late", "Late Elf", "x", "")[0]
    assert store.shuffle() and store.remove(1) is False


def test_a_gift_is_three_to_five_different_anime_and_a_guess(store):
    join(store, 4)
    assert "after the shuffle" in store.submit(1, PICKS, "", 2)
    store.shuffle(random.Random(1))
    assert "not part" in store.submit(99, PICKS, "", 2)
    for bad in (["A", "B"], list("ABCDEF"), ["A", " a ", "B"], ["A", "B", "x" * 101]):
        assert store.submit(1, bad, "", 2), bad
    for bad_guess in (None, 1, 99):
        assert "Guess" in store.submit(1, PICKS, "", bad_guess), bad_guess
    assert store.gift_from(1) is None and store.person(1)["guess_id"] is None
    assert store.submit(1, ["A", "", " B ", "C", "D", "E"], " hi ", 2) is None, "blank lines don't count"
    gift = store.gift_from(1)
    assert db.picks_of(gift) == list("ABCDE") and gift["note"] == "hi" and store.person(1)["guess_id"] == 2


def test_picks_and_guess_can_change_until_the_threads_open_then_the_guess_is_locked(store):
    pairs = shuffled(store)
    assert store.submit(1, PICKS, "", 2) is None
    assert store.submit(1, ["A", "B", "C"], "", 3) is None and store.person(1)["guess_id"] == 3
    assert store.gift_to(pairs[1]) is None, "waiting picks are invisible to the recipient"
    assert [r["recipient_id"] for r in store.ready()] == [pairs[1]]
    assert {p["user_id"] for p in store.missing()} == {2, 3, 4}
    post_all(store)
    assert store.opened() and store.ready() == []
    assert db.picks_of(store.gift_to(pairs[1])) == ["A", "B", "C"]
    assert store.person(pairs[1])["thread_id"] == 1000 + pairs[1]
    assert "already in their thread" in store.submit(1, PICKS, "", 2)
    assert store.submit(2, PICKS, "", 4) is None, "a late Santa can still send picks"
    assert store.person(2)["guess_id"] is None, "but not a guess: the threads show who is who"


def test_a_late_santa_needs_no_guess(store):
    shuffled(store)
    store.submit(1, PICKS, "", 2)
    post_all(store)
    assert store.submit(2, PICKS, "", None) is None


def test_waiting_posts_come_in_the_order_of_recipients_names_not_santas(store):
    shuffled(store, 6)
    for n in range(1, 7):
        store.submit(n, PICKS, "", n % 6 + 1)
    assert [r["recipient_name"] for r in store.ready()] == [f"user{n}" for n in range(1, 7)]


def test_rerolls_walk_the_list_and_a_santa_can_replace_it_when_all_are_seen(store):
    pairs = shuffled(store)
    recipient = pairs[1]
    store.submit(1, PICKS + ["Nana"], "", 2)
    post_all(store)
    first = store.gift_to(recipient)["id"]
    assert store.reroll(recipient, first, 1) == "next"
    assert store.reroll(recipient, first, 1) is None, "a second press of an old button must not skip a pick"
    assert store.reroll(recipient, first, 2) == "next"
    assert store.reroll(recipient, first, 3) == "next"
    assert store.reroll(recipient, first, 4) == "exhausted", "the end is after the last pick sent, here the fourth"
    assert [p["user_id"] for p in store.exhausted()] == [1]
    assert store.submit(1, ["D", "E", "F"], "", 3) is None
    assert store.person(1)["guess_id"] == 2, "the guess stays as it was locked"
    assert store.exhausted() == [] and len(store.ready()) == 1 and store.gift_to(recipient) is None
    post_all(store)
    second = store.gift_to(recipient)
    assert second["id"] != first and db.picks_of(second) == ["D", "E", "F"]
    assert store.accept(recipient, first, 1) is False
    assert store.accept(recipient, second["id"], 1) is True
    assert store.accept(recipient, second["id"], 1) is False and store.reroll(recipient, second["id"], 1) is None


def test_only_the_recipient_can_answer_a_gift(store):
    pairs = shuffled(store)
    store.submit(1, PICKS, "", 2)
    post_all(store)
    gift = store.gift_to(pairs[1])["id"]
    assert store.recipient_of_gift(gift) == pairs[1] and store.recipient_of_gift(999) is None
    outsider = next(u for u in pairs if u != pairs[1])
    assert store.accept(outsider, gift, 1) is False and store.reroll(outsider, gift, 1) is None


def test_the_recipient_guesses_their_santa_until_the_reveal(store):
    shuffled(store)
    assert "yet" in store.guess_santa(1, 2), "not before their thread exists"
    for n in range(1, 5):
        store.submit(n, PICKS, "", n % 4 + 1)
    post_all(store)
    assert "Guess" in store.guess_santa(1, 1) and "Guess" in store.guess_santa(1, 99)
    assert store.guess_santa(1, 2) is None and store.guess_santa(1, 3) is None
    assert store.person(1)["santa_guess_id"] == 3
    store.finish()
    assert "over" in store.guess_santa(1, 2)


def test_the_reveal_rows_say_which_guesses_were_right(store):
    pairs = shuffled(store)
    santa, recipient = 1, pairs[1]
    wrong = next(u for u in pairs if u not in (santa, recipient))
    store.submit(santa, PICKS, "", recipient)
    post_all(store)
    store.guess_santa(recipient, wrong)
    row = next(r for r in store.reveal_rows() if r["santa_id"] == santa)
    assert (row["recipient_id"], row["guess_id"], row["santa_guess_id"]) == (recipient, recipient, wrong)
    assert row["guess_name"] == f"user{recipient}" and row["santa_guess_name"] == f"user{wrong}"


def test_reset_empties_everything_and_a_backup_opens_as_the_same_event(store, tmp_path):
    shuffled(store)
    store.submit(1, PICKS, "", 2)
    store.set("deliver_at", "2026-12-24T14:30:00+00:00")
    store.set("forum_id", 55)
    copy = tmp_path / "copy.db"
    copy.write_bytes(store.snapshot())
    restored = db.Store(str(copy))
    assert restored.phase() == "gifting" and len(restored.people()) == 4
    assert db.picks_of(restored.gift_from(1))[0] == "Frieren"
    old_id = store.gift_from(1)["id"]
    post_all(store)
    store.reset()
    assert store.phase() == "signup" and store.people() == [] and store.gift_from(1) is None
    assert not store.opened() and store.get("deliver_at") == "" and store.get("forum_id") == "", "channels are chosen again"
    shuffled(store)
    store.submit(1, PICKS, "", 2)
    assert store.gift_from(1)["id"] > old_id, "ids are never reused, so buttons from the last event stay dead"


def test_who_can_be_dmed_is_remembered(store):
    join(store, 3)
    assert store.unreachable() == [] and len(store.unconfirmed_dms()) == 3
    store.set_dm(1, True)
    store.set_dm(2, False)
    store.set_dm(99, False)
    assert [p["user_id"] for p in store.unreachable()] == [2]
    assert [p["user_id"] for p in store.unconfirmed_dms()] == [2, 3]
    store.register(2, "user2", "Elf 2", "new", "")
    assert [p["user_id"] for p in store.unreachable()] == [2], "editing a sign-up forgets nothing"


def test_the_santa_of_a_gift_can_be_found(store):
    shuffled(store)
    store.submit(1, PICKS, "", 2)
    assert store.santa_of_gift(store.gift_from(1)["id"]) == 1 and store.santa_of_gift(999) is None


def test_changes_are_noticed_for_the_backup(store):
    assert not store.dirty()
    join(store, 1)
    assert store.dirty()
    store.mark_backed_up()
    assert not store.dirty()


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
