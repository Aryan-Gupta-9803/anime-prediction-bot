"""/santa-gift: the owner sees who has no anime and steps in for a Santa who has gone quiet."""
import sqlite3

import santa_db as db
from pretend_discord import boxes, text_of
from test_santa_flow import ALIASES, CONTACT, DM_GIFT, RATE, everything, run


def pair(e):
    """A quiet Santa and the member left without an anime."""
    santa = e.players[0]
    return santa, e.recipient_of(santa)


async def gift(e, who=None, **options):
    if who is not None:
        options["member"] = str(who.id)
    return await e.command("santa-gift", **options)


def dms(e, who):
    return [d[0] for d in e.discord.dms.get(who.id, [])]


async def everyone_but(e, quiet):
    for who in e.players:
        if who is not quiet:
            await e.send_gift(who, f"Show {e.players.index(who)}")


# ---- seeing who is left ------------------------------------------------------------------------------------------------

def test_the_owner_sees_who_has_no_anime_without_learning_any_match(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa, left = pair(e)
        other_quiet = e.someone_else(santa)
        for who in e.players:
            if who not in (santa, other_quiet):
                await e.send_gift(who, "Sent Show")
        reply = await gift(e)
        assert reply.ephemeral
        without, waiting = reply.text.split("waiting", 1)
        for who in e.players:
            name_expected = who in (left, e.recipient_of(other_quiet))
            assert (who.name in without) == name_expected, who.name
            assert (who.name in waiting) == (not name_expected), who.name
        assert not [a for a in ALIASES.values() if a in reply.text] and "Sent Show" not in reply.text
        panel = await e.command("santa-admin")
        assert "/santa-gift" in panel.text

        offered = await e.discord.suggest(e.owner, "santa-gift", "member", "")
        assert {c["value"] for c in offered} == {str(left.id), str(e.recipient_of(other_quiet).id)}
        assert await e.discord.suggest(e.cohost, "santa-gift", "member", "") == []
        refused = await e.command("santa-gift", who=e.cohost)
        assert "Only the bot's owner" in refused.text

    run(monkeypatch, tmp_path, scenario)


def test_picking_only_a_member_shows_what_they_like(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        for who in e.players:
            await e.register(who, link=f"anilist.co/user/{who.name}")
        await e.shuffle()
        santa, left = pair(e)
        reply = await gift(e, left)
        assert left.name in reply.text and f"https://anilist.co/user/{left.name}" in reply.text
        assert e.store.person(left.id)["likes"] in reply.text and "horror" in reply.text
        assert santa.name not in reply.text and ALIASES[santa.name] not in reply.text
        assert ALIASES[left.name] not in reply.text and e.store.gift_from(santa.id) is None

    run(monkeypatch, tmp_path, scenario)


# ---- stepping in -------------------------------------------------------------------------------------------------------

def test_before_the_threads_open_the_hosts_pick_waits_for_the_posting(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa, left = pair(e)
        await everyone_but(e, santa)
        posts = len(e.discord.posts)
        reply = await gift(e, left, anime="Haibane Renmei", note="from me")
        assert reply.ephemeral and "Post Now" in reply.text and ALIASES[santa.name] not in reply.text
        assert len(e.discord.posts) == posts and not e.discord.thread_names, "threads open together"
        assert "Everyone has an anime" in (await gift(e)).text.split("waiting")[0]

        done = await e.threads()
        assert "Posted 4 of 4" in done.text
        (card,) = e.thread(left)
        text = text_of(card)
        assert "A gift from the host" in text and f"**{ALIASES[santa.name]}**" in text, "the hint to guess stays"
        assert "Haibane Renmei" in text and "from me" in text and santa.name not in text
        assert CONTACT in everything(card)
        notice = dms(e, santa)[-1]
        assert "host stepped in" in notice and left.name in notice and "Your gift is up" not in notice

    run(monkeypatch, tmp_path, scenario)


def test_once_threads_are_open_the_hosts_pick_is_posted_at_once(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa, left = pair(e)
        await e.threads()
        other = e.someone_else(santa)
        await e.send_gift(other, "Still Waiting")
        await e.threads("20:00")
        due = e.store.get("deliver_at")
        saved = len(e.backups())

        reply = await gift(e, left, anime="Haibane Renmei")
        thread = e.store.person(left.id)["thread_id"]
        assert f"<#{thread}>" in reply.text and len(e.discord.thread_names) == 4
        placeholder, card = e.thread(left)
        assert "Haibane Renmei" in text_of(card) and f"<@{left.id}>" in card["content"] and "host" in card["content"]
        assert e.store.get("deliver_at") == due, "the set time is untouched"
        assert e.store.gift_from(other.id)["state"] == "queued", "nobody else's gift goes out"
        assert "host stepped in" in dms(e, santa)[-1] and len(e.backups()) == saved + 1
        assert (await e.rate(left, card, 9)).kind == "update"

    run(monkeypatch, tmp_path, scenario)


def test_a_hosts_pick_earns_no_santa_points_but_the_guess_still_counts(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa, left = pair(e)
        await e.threads()
        await gift(e, left, anime="Haibane Renmei")
        card = e.thread(left)[-1]
        form = await e.discord.press(left, card, RATE)
        assert "no points" in str(form.modal)
        await e.discord.submit(left, form, 9)
        mine = (await e.command("santa-status", who=left)).text
        assert "from the host" in mine and ALIASES[santa.name] in mine and santa.name not in mine
        await e.guess_santa(left, card, santa)
        theirs = (await e.command("santa-status", who=santa)).text
        assert "host stepped in" in theirs and "Haibane Renmei" in theirs and "no points" in theirs
        match = await e.discord.press(santa, e.hub, "santa:match")
        assert "host stepped in" in match.text

        ask = await e.ask("Reveal")
        before = len(e.discord.posts)
        await e.discord.press(e.owner, ask, "Reveal everything")
        listing = "\n".join(e.hub_posts(before))
        assert "Host's pick: Haibane Renmei · ⭐ 9/10" in listing
        assert f"**{santa.name}** — 0 pts" in listing and f"**{left.name}** — 5 pts" in listing
        after = (await e.command("santa-status", who=santa)).text
        assert "host stepped in" in after and "no points" in after

    run(monkeypatch, tmp_path, scenario)


def test_a_santa_who_returns_before_the_posting_replaces_the_hosts_pick(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa, left = pair(e)
        await gift(e, left, anime="Haibane Renmei")
        again = await gift(e, left, anime="Texhnolyze")
        assert "Saved" in again.text and e.store.gift_from(santa.id)["anime"] == "Texhnolyze", "the owner can change it"
        form = await e.discord.press(santa, e.hub, "santa:gift")
        assert [b.get("value") or "" for b in boxes(form)] == ["", ""], "their own form starts empty"
        await e.discord.submit(santa, form, "My Own Pick", "")
        row = e.store.gift_from(santa.id)
        assert (row["anime"], row["by_host"]) == ("My Own Pick", 0)
        refused = await gift(e, left, anime="Too Late")
        assert "Their Santa has sent one" in refused.text
        await e.threads()
        assert "A gift from Snow Fox" in text_of(e.thread(left)[0])
        await e.rate(left, e.thread(left)[0], 8)
        assert db.points(e.store.reveal_rows())[santa.id] == 8

    run(monkeypatch, tmp_path, scenario)


def test_a_santa_who_returns_after_the_posting_is_told_why(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa, left = pair(e)
        await e.threads()
        await gift(e, left, anime="Haibane Renmei")
        reply = await e.discord.press(santa, e.dm_message(santa), DM_GIFT)
        assert reply.kind == "reply" and "host stepped in" in reply.text
        refused = await gift(e, left, anime="Second Try")
        assert "already have an anime" in refused.text

    run(monkeypatch, tmp_path, scenario)


def test_nobody_is_nagged_to_rate_or_send_once_the_host_has_stepped_in(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa, left = pair(e)
        await e.threads()
        await gift(e, left, anime="Haibane Renmei")
        assert left.id not in [p["user_id"] for p in e.store.unrated()], "no points ride on it"
        assert santa.id not in [p["user_id"] for p in e.store.missing()]
        panel = await e.command("santa-admin")
        assert "0 of 4" in panel.text and "Picked by you: **1**" in panel.text
        ask = await e.ask("Reveal")
        assert "Still without an anime: 3" in ask.text and "/santa-gift" in ask.text

    run(monkeypatch, tmp_path, scenario)


def test_a_pick_that_cannot_be_posted_waits_and_says_so(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa, left = pair(e)
        await e.threads()
        thread = e.store.person(left.id)["thread_id"]
        e.discord.forbid_channels.add(thread)
        reply = await gift(e, left, anime="Haibane Renmei")
        assert "couldn't post" in reply.text and "Post Now" in reply.text
        assert e.store.gift_from(santa.id)["state"] == "queued"
        e.discord.forbid_channels.clear()
        await e.threads()
        assert "Haibane Renmei" in text_of(e.thread(left)[-1])

    run(monkeypatch, tmp_path, scenario)


def test_stepping_in_is_refused_when_it_makes_no_sense(monkeypatch, tmp_path):
    async def scenario(e):
        assert "after the shuffle" in (await gift(e)).text
        await e.signed_up()
        early = await e.command("santa-gift", member=str(e.players[0].id), anime="X")
        assert "after the shuffle" in early.text
        await e.shuffle()
        santa, left = pair(e)
        assert "suggestion" in (await e.command("santa-gift", member="Bob", anime="X")).text
        assert "suggestion" in (await e.command("santa-gift", member="12345", anime="X")).text
        assert "Choose who" in (await e.command("santa-gift", anime="X")).text
        assert "one anime" in (await gift(e, left, anime="   ")).text and e.store.gift_from(santa.id) is None
        await e.reveal()
        assert "before the reveal" in (await gift(e, left, anime="X")).text

    run(monkeypatch, tmp_path, scenario)


def test_the_hosts_pick_cannot_hide_a_link_or_land_during_a_posting(monkeypatch, tmp_path):
    async def scenario(e):
        import asyncio
        await e.matched()
        await e.everyone_sends()
        santa, left = pair(e)
        e.store.conn.execute("DELETE FROM gifts WHERE santa_id = ?", (santa.id,))
        e.store.conn.commit()
        e.discord.slow = True
        trap = "a [b](c) [claim](https://evil.example)"
        posting, stepping = await asyncio.gather(e.santa.release(), e.santa.stand_in(left.id, trap, ""))
        assert "Posted" in posting and "Posted in" in stepping, "one after the other"
        assert len(e.discord.thread_names) == 4 and len(e.thread(left)) == 2
        assert "](" not in everything(e.thread(left)[-1])

    run(monkeypatch, tmp_path, scenario)


# ---- databases from before this command --------------------------------------------------------------------------------

BEFORE = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE people (
    user_id INTEGER PRIMARY KEY, name TEXT NOT NULL, codename TEXT NOT NULL, codename_key TEXT NOT NULL UNIQUE,
    likes TEXT NOT NULL, dislikes TEXT NOT NULL, link TEXT NOT NULL DEFAULT '', recipient_id INTEGER UNIQUE,
    santa_guess_id INTEGER, thread_id INTEGER, dm_ok INTEGER);
CREATE TABLE gifts (santa_id INTEGER PRIMARY KEY, anime TEXT NOT NULL, note TEXT NOT NULL, state TEXT NOT NULL,
    rating INTEGER);
INSERT INTO meta VALUES ('phase', 'gifting');
INSERT INTO people VALUES (1, 'a', 'A', 'a', 'x', '', '', 2, NULL, NULL, 1);
INSERT INTO people VALUES (2, 'b', 'B', 'b', 'x', '', '', 3, NULL, NULL, 1);
INSERT INTO people VALUES (3, 'c', 'C', 'c', 'x', '', '', 1, NULL, NULL, 1);
INSERT INTO gifts VALUES (1, 'Kept', 'n', 'delivered', 7);
"""


def test_the_running_database_gains_the_new_column_and_keeps_everything(tmp_path):
    path = tmp_path / "santa.db"
    conn = sqlite3.connect(path)
    conn.executescript(BEFORE)
    conn.close()
    old = path.read_bytes()
    first_copy = tmp_path / "santa-before-update.db"
    first_copy.write_bytes(b"the copy from the first update")
    store = db.Store(str(path))
    kept = store.gift_from(1)
    assert (kept["anime"], kept["rating"], kept["by_host"]) == ("Kept", 7, 0)
    assert [p["top10"] for p in store.people()] == ["", "", ""] and store.person(1)["likes"] == "x"
    assert store.stand_in(3, "Host Show", "") is None and store.gift_from(2)["by_host"] == 1
    assert not store.upgraded and first_copy.read_bytes() == b"the copy from the first update", "left alone"
    assert db.inspect(old) == {"people": 3, "phase": "gifting"}
    store.restore(old)
    assert store.gift_from(1)["by_host"] == 0 and store.gift_from(2) is None
    store.close()
    assert db.Store(str(path)).gift_from(1)["anime"] == "Kept"


def test_the_previous_release_can_still_write_to_the_new_database(tmp_path):
    store = db.Store(str(tmp_path / "santa.db"))
    store.conn.execute("INSERT OR REPLACE INTO gifts(santa_id, anime, note, state) VALUES (1, 'x', '', 'queued')")
    assert store.gift_from(1)["by_host"] == 0, "so rolling back needs no repair"
    store.conn.execute("INSERT INTO people(user_id, name, codename, codename_key, link, likes, dislikes) "
                       "VALUES (1, 'a', 'A', 'a', '', 'x', '')")
    assert store.person(1)["top10"] == ""
