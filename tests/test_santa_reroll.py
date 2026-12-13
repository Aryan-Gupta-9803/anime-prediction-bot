"""/santa-reroll: someone has already seen their anime, so the owner asks their Santa for another."""
import santa_db as db
from pretend_discord import text_of
from test_santa_flow import ALIASES, DM_GIFT, everything, run


async def posted(e, santa_anime="Old Show"):
    """Every gift is in its thread. Returns one Santa and the member they gave to."""
    await e.matched()
    santa = e.players[0]
    for who in e.players:
        await e.send_gift(who, santa_anime if who is santa else f"Show {e.players.index(who)}")
    await e.threads()
    return santa, e.recipient_of(santa)


async def reroll(e, member, who=None):
    return await e.command("santa-reroll", who=who, member=str(member.id))


def test_the_santa_is_asked_and_the_new_anime_goes_into_the_thread_at_once(monkeypatch, tmp_path):
    async def scenario(e):
        santa, left = await posted(e)
        await e.rate(left, e.thread(left)[-1], "3")
        backups = len(e.backups())
        reply = await reroll(e, left)
        assert reply.ephemeral and left.name in reply.text
        assert santa.name not in reply.text and ALIASES[santa.name] not in reply.text

        dm = e.dm_message(santa)
        assert left.name in dm["content"] and "Old Show" in dm["content"] and "Send Gift" in dm["content"]
        assert "Submit Gift" in everything(dm), "the card says a new one is wanted, not that it's in the thread"
        assert len(e.backups()) == backups + 1

        same = await e.send_gift(santa, "old  show", "", source=dm)
        assert "already seen" in same.text and e.store.gift_from(santa.id)["anime"] == "Old Show"

        done = await e.send_gift(santa, "New Show", "fresh", source=dm)
        thread = e.thread(left)
        assert "New Show" in text_of(thread[-1]) and "replaces" in text_of(thread[-1])
        assert f"<#{e.store.person(left.id)['thread_id']}>" in done.text
        gift = e.store.gift_from(santa.id)
        assert (gift["state"], gift["rating"], gift["reroll"]) == ("delivered", None, 0)
        again = await e.discord.press(santa, dm, DM_GIFT)
        assert "already in their thread" in again.text

    run(monkeypatch, tmp_path, scenario)


def test_the_owner_sees_who_is_still_waiting_and_can_step_in(monkeypatch, tmp_path):
    async def scenario(e):
        santa, left = await posted(e)
        await reroll(e, left)
        listing = await e.command("santa-gift")
        assert "new one" in listing.text and left.name in listing.text and santa.name not in listing.text
        offered = await e.discord.suggest(e.owner, "santa-gift", "member", "")
        assert [c["value"] for c in offered] == [str(left.id)]
        assert left.id not in [p["user_id"] for p in e.store.unrated()], "no reminder to rate a show they've seen"

        await e.command("santa-gift", member=str(left.id), anime="Host Pick")
        assert "Host Pick" in text_of(e.thread(left)[-1])
        assert not e.store.rerolling()

    run(monkeypatch, tmp_path, scenario)


def test_only_a_posted_anime_can_be_rerolled_and_only_by_the_owner(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        left = e.recipient_of(santa)
        await e.send_gift(santa, "Old Show")
        early = await reroll(e, left)
        assert "nothing to reroll" in early.text and e.store.gift_from(santa.id)["reroll"] == 0
        await e.threads()
        refused = await reroll(e, left, who=e.cohost)
        assert "Only the bot's owner" in refused.text and e.store.gift_from(santa.id)["reroll"] == 0
        assert await e.discord.suggest(e.cohost, "santa-reroll", "member", "") == []
        offered = await e.discord.suggest(e.owner, "santa-reroll", "member", "")
        assert [c["value"] for c in offered] == [str(left.id)]
        await e.reveal()
        late = await reroll(e, left)
        assert "before the reveal" in late.text

    run(monkeypatch, tmp_path, scenario)


def test_closed_dms_are_reported_and_the_santa_can_still_use_the_hub(monkeypatch, tmp_path):
    async def scenario(e):
        santa, left = await posted(e)
        e.discord.closed_for.add(santa.id)
        reply = await reroll(e, left)
        assert "Couldn't DM" in reply.text and santa.name not in reply.text
        await e.send_gift(santa, "New Show", "")
        assert "New Show" in text_of(e.thread(left)[-1])

    run(monkeypatch, tmp_path, scenario)


def test_a_replacement_that_fails_to_post_waits_for_post_now(monkeypatch, tmp_path):
    async def scenario(e):
        santa, left = await posted(e)
        await reroll(e, left)
        thread_id = e.store.person(left.id)["thread_id"]
        e.discord.forbid_channels.add(thread_id)
        reply = await e.send_gift(santa, "New Show", "")
        assert "couldn't post" in reply.text and e.store.gift_from(santa.id)["state"] == "queued"
        assert "waiting" in (await reroll(e, left)).text
        e.discord.forbid_channels.discard(thread_id)
        await e.threads()
        assert "replaces" in text_of(e.thread(left)[-1])
        assert e.store.gift_from(santa.id)["reroll"] == 0

    run(monkeypatch, tmp_path, scenario)


def test_remaking_a_deleted_thread_does_not_cancel_the_request(monkeypatch, tmp_path):
    async def scenario(e):
        santa, left = await posted(e)
        await reroll(e, left)
        e.store.delivered(left.id, e.store.person(left.id)["thread_id"])     # what remaking their thread does
        assert e.store.gift_from(santa.id)["reroll"] == 1 and e.store.submit_problem(santa.id) is None
        assert e.store.phase() == db.GIFTING

    run(monkeypatch, tmp_path, scenario)
