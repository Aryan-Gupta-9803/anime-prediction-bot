"""Starting an event in chosen channels, the DMs, and the owner's command center."""
import asyncio
from datetime import datetime

import discord

import santa_db as db
from pretend_discord import FORUM, HUB, OTHER_CHANNEL, TEST_FORUM, WELCOME, File, buttons, text_of
from test_santa_flow import ALIASES, DM_GIFT, RATE, run

ADMIN = "santa:admin:"


def dms(e, who, since=0):
    return [d[0] for d in e.discord.dms.get(who.id, [])][since:]


def enabled(panel) -> set:
    return {c["custom_id"].removeprefix(ADMIN) for row in panel.message["components"] for c in row["components"]
            if not c.get("disabled")}


def channels(e):
    return e.store.get("hub_channel_id"), e.store.get("forum_id")


def the_test_channels(e):
    return e.open_hub(e.discord.test_channel, e.discord.test_forum, e.discord.test_channel)


async def restore(e, file=None, confirm=True):
    options = {"file": file} if file else {}
    reply = await e.command("santa-restore", **options)
    if confirm and reply.asks_to_confirm:
        await e.discord.press(e.owner, reply, "Restore this backup")
    return reply


def hub_in(e, channel_id):
    return e.discord.messages[channel_id][int(e.store.get("hub_message_id"))]


# ---- starting ---------------------------------------------------------------------------------------------------------

def test_start_uses_the_chosen_channel_and_forum(monkeypatch, tmp_path):
    async def scenario(e):
        reply = await the_test_channels(e)
        assert reply.ephemeral and channels(e) == (str(OTHER_CHANNEL), str(TEST_FORUM))
        assert e.store.get("welcome_id") == str(OTHER_CHANNEL)
        hub = hub_in(e, OTHER_CHANNEL)
        assert e.discord.pins == [int(hub["id"])] and buttons(hub) == ["santa:register"]
        before = len(e.discord.posts)
        for who in e.players:
            form = await e.discord.press(who, hub, "santa:register")
            await e.discord.submit(who, form, ALIASES[who.name], "", "ten", "likes", "")
        assert {c for c, _, _ in e.discord.posts[before:]} == {OTHER_CHANNEL}, "joining messages go there"
        await e.shuffle()
        santa = e.players[0]
        form = await e.discord.press(santa, hub, "santa:gift")
        await e.discord.submit(santa, form, "A", "")
        await e.threads()
        assert [t["parent_id"] for t in e.discord.threads.values()] == [str(TEST_FORUM)] * 4
        assert not {HUB, WELCOME} & {c for c, _, _ in e.discord.posts}, "the real channels never hear about the test"

    run(monkeypatch, tmp_path, scenario)


def test_start_refuses_channels_the_bot_cannot_use(monkeypatch, tmp_path):
    async def scenario(e):
        e.discord.deny(FORUM, send_messages_in_threads=True)
        e.discord.deny(OTHER_CHANNEL, embed_links=True)
        forum = await e.open_hub()
        assert "send messages in threads" in forum.text and forum.ephemeral
        hub = await e.open_hub(e.discord.test_channel, e.discord.test_forum)
        assert "embed links" in hub.text
        e.discord.deny(WELCOME, send_messages=True)
        welcome = await e.open_hub(forum=e.discord.test_forum)
        assert "<#%d>" % WELCOME in welcome.text and "send messages" in welcome.text
        assert channels(e) == ("", "") and not e.discord.posts
        assert "santa-start" in (await e.command("santa-admin")).text

    run(monkeypatch, tmp_path, scenario)


def test_a_rehearsal_is_reset_and_the_real_event_starts_elsewhere(monkeypatch, tmp_path):
    async def scenario(e):
        await the_test_channels(e)
        test_hub = hub_in(e, OTHER_CHANNEL)
        remembered = {**test_hub}
        form = await e.discord.press(e.players[0], test_hub, "santa:register")
        await e.discord.submit(e.players[0], form, "Test Elf", "", "ten", "likes", "")
        ask = await e.ask("Reset")
        await e.discord.press(e.owner, ask, "Erase the event")
        assert not buttons(test_hub) and channels(e) == ("", "")

        await e.signed_up()
        assert channels(e) == (str(HUB), str(FORUM))
        assert [p["codename"] for p in e.store.people()] == list(ALIASES.values()), "nothing carried over"
        old = await e.discord.press(e.players[0], remembered, "santa:register")
        assert old.kind == "reply" and "no longer in use" in old.text

    run(monkeypatch, tmp_path, scenario)


def test_moving_a_running_event_asks_first(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        first = e.hub
        remembered = {**first}
        ask = await e.open_hub(e.discord.test_channel, e.discord.test_forum)
        assert "4 people" in ask.text and "Reset" in ask.text
        await e.discord.press(e.owner, ask, "Cancel")
        assert channels(e) == (str(HUB), str(FORUM)) and buttons(first)

        ask = await e.open_hub(e.discord.test_channel, e.discord.test_forum)
        await e.discord.press(e.owner, ask, "Move the event")
        assert channels(e) == (str(OTHER_CHANNEL), str(TEST_FORUM)) and len(e.store.people()) == 4
        assert not buttons(first) and buttons(hub_in(e, OTHER_CHANNEL)) == ["santa:register"]
        old = await e.discord.press(e.players[0], remembered, "santa:register")
        assert "no longer in use" in old.text

        current = hub_in(e, OTHER_CHANNEL)
        again = await the_test_channels(e)
        assert "Posted the hub" in again.text, "re-posting in the same channels needs no question"
        assert e.store.get("welcome_id") == str(OTHER_CHANNEL), "the welcome channel can change without a question"
        assert hub_in(e, OTHER_CHANNEL) is not current and not buttons(current)

    run(monkeypatch, tmp_path, scenario)


def test_a_finished_event_is_reset_before_the_next_start(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        ask = await e.ask("Reveal")
        await e.discord.press(e.owner, ask, "Reveal everything")
        refused = await e.open_hub()
        assert "Reset" in refused.text and e.store.phase() == db.REVEALED

    run(monkeypatch, tmp_path, scenario)


# ---- direct messages ----------------------------------------------------------------------------------------------------

def test_signing_up_checks_dms_and_says_when_they_are_closed(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        alice, bob = e.players[:2]
        e.discord.closed_for.add(bob.id)
        fine = await e.register(alice)
        assert fine.ephemeral and "couldn't DM" not in fine.text
        (hello,) = dms(e, alice)
        assert "Snow Fox" in hello
        closed = await e.register(bob)
        assert "couldn't DM" in closed.text and "Privacy Settings" in closed.text and e.store.person(bob.id), "still in"
        assert f"Can't DM: {bob.name}" in (await e.command("santa-admin")).text
        await e.register(alice, "Snow Leopard")
        assert len(dms(e, alice)) == 1, "editing doesn't message them again"
        e.discord.closed_for.clear()
        fixed = await e.register(bob)
        assert "couldn't DM" not in fixed.text and len(dms(e, bob)) == 1
        assert "Can't DM" not in (await e.command("santa-admin")).text

    run(monkeypatch, tmp_path, scenario)


def test_each_santa_is_dmed_who_they_gift_and_nobody_else(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        deaf = e.players[3]
        e.discord.closed_for.add(deaf.id)
        counts = {p.id: len(dms(e, p)) for p in e.players}
        reply = await e.shuffle()
        assert f"Couldn't DM: {deaf.name}" in reply.text and e.store.phase() == db.GIFTING
        for santa in e.players[:3]:
            (message,) = dms(e, santa, counts[santa.id])
            receiver = e.recipient_of(santa)
            assert receiver.name in message and e.store.person(receiver.id)["likes"] in message
            others = [p for p in e.players if p not in (santa, receiver)]
            assert not [p for p in others if p.name in message or str(p.id) in message]
        view = await e.discord.press(deaf, e.hub, "santa:match")
        assert e.recipient_of(deaf).name in view.text, "closed DMs don't stop anyone"

    run(monkeypatch, tmp_path, scenario)


def test_santas_hear_by_dm_when_their_gift_goes_up(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        receiver = e.recipient_of(santa)
        await e.send_gift(santa)
        counts = {p.id: len(dms(e, p)) for p in e.players}
        await e.threads()
        (live,) = dms(e, santa, counts[santa.id])
        thread = e.store.person(receiver.id)["thread_id"]
        assert receiver.name in live and f"<#{thread}>" in live and "react" in live
        assert all(len(dms(e, p)) == counts[p.id] for p in e.players if p is not santa)

    run(monkeypatch, tmp_path, scenario)


def test_closed_dms_never_stop_posting_or_rating(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        receiver = e.recipient_of(santa)
        await e.send_gift(santa)
        e.discord.closed_for.update({santa.id, receiver.id})
        ask = await e.threads()
        assert "Posted 1 of 1" in ask.text and f"Couldn't DM: {santa.name}" in ask.text
        (card,) = e.thread(receiver)
        assert (await e.rate(receiver, card, 10)).kind == "update"
        assert e.store.unreachable()[0]["user_id"] == santa.id

    run(monkeypatch, tmp_path, scenario)


def test_remind_nudges_santas_who_owe_a_gift_and_receivers_who_havent_rated(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        a, b, c, d = e.players
        for santa in (a, b):
            await e.send_gift(santa)
        await e.threads()
        rated, unrated = e.recipient_of(a), e.recipient_of(b)
        await e.rate(rated, e.thread(rated)[0], 5)
        counts = {p.id: len(dms(e, p)) for p in e.players}
        panel = await e.command("santa-admin")
        await e.discord.press(e.owner, panel, "Remind")
        owing = {c, d, unrated}
        assert f"Reminded {len(owing)}" in panel.text
        for who in e.players:
            sent = dms(e, who, counts[who.id])
            assert len(sent) == (1 if who in owing else 0), who.name
            if who in (c, d):
                assert e.recipient_of(who).name in sent[0] and "Send Gift" in sent[0]
            if who is unrated:
                assert "rated" in sent[0] and f"<#{e.store.person(who.id)['thread_id']}>" in sent[0]

    run(monkeypatch, tmp_path, scenario)


def test_check_dms_retries_only_those_not_known_to_work(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        bob = e.players[1]
        e.discord.closed_for.add(bob.id)
        for who in e.players:
            await e.register(who)
        counts = {p.id: len(dms(e, p)) for p in e.players}
        panel = await e.command("santa-admin")
        await e.discord.press(e.owner, panel, "Check DMs")
        assert f"Couldn't DM: {bob.name}" in panel.text
        e.discord.closed_for.clear()
        await e.discord.press(e.owner, panel, "Check DMs")
        assert "reached 1" in panel.text and len(dms(e, bob)) == 1
        assert all(len(dms(e, p)) == counts[p.id] for p in e.players if p is not bob)
        await e.discord.press(e.owner, panel, "Check DMs")
        assert "worked" in panel.text and len(dms(e, bob)) == 1

    run(monkeypatch, tmp_path, scenario)


# ---- the command center -------------------------------------------------------------------------------------------------

def test_only_the_owner_gets_or_uses_the_command_center(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        panel = await e.command("santa-admin")
        assert panel.ephemeral and "Signed up: **4**" in panel.text
        for who in (e.cohost, e.players[0]):
            for button in ("shuffle", "reset", "check_dms", "refresh"):
                custom = ADMIN + button.replace("check_dms", "dms")
                refused = await e.discord.press(who, {**panel.message}, custom)
                assert refused.kind == "reply" and "Only the bot's owner" in refused.text, button
            removed = await e.discord.choose(who, panel, ADMIN + "remove", e.players[1])
            assert "Only the bot's owner" in removed.text
        assert e.store.phase() == db.SIGNUP and len(e.store.people()) == 4

    run(monkeypatch, tmp_path, scenario)


def test_the_buttons_follow_the_stage(monkeypatch, tmp_path):
    async def scenario(e):
        unstarted = await e.command("santa-admin")
        assert "santa-start" in unstarted.text and enabled(unstarted) == {"refresh"}
        await e.signed_up()
        assert enabled(await e.command("santa-admin")) == {"refresh", "shuffle", "dms", "reset", "remove"}
        await e.shuffle()
        assert enabled(await e.command("santa-admin")) == {"refresh", "post", "time", "cancel", "remind", "dms", "reveal",
                                                           "reset"}
        ask = await e.ask("Reveal")
        await e.discord.press(e.owner, ask, "Reveal everything")
        assert enabled(await e.command("santa-admin")) == {"refresh", "dms", "reset"}

    run(monkeypatch, tmp_path, scenario)


def test_a_whole_event_run_from_the_command_center(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        extra = e.discord.person("Extra")
        form = await e.discord.press(extra, e.hub, "santa:register")
        await e.discord.submit(extra, form, "Spare Elf", "", "ten", "likes", "")
        panel = await e.command("santa-admin")
        await e.discord.choose(e.owner, panel, ADMIN + "remove", extra)
        assert "Removed" in panel.text and e.store.person(extra.id) is None and "Signed up: **4**" in panel.text

        await e.discord.press(e.owner, panel, "Shuffle")
        assert "4 people" in panel.text and e.store.phase() == db.SIGNUP, "it asks first"
        await e.discord.press(e.owner, panel, "Shuffle now")
        assert e.store.phase() == db.GIFTING and "Shuffled 4" in panel.text and "Stage: **gifting**" in panel.text
        assert "post" in enabled(panel)

        form = await e.discord.press(e.owner, panel, "Set Time")
        await e.discord.submit(e.owner, form, "20:00")
        due = datetime.fromisoformat(e.store.get("deliver_at"))
        stamp = f"<t:{int(due.timestamp())}:f>"
        panel = await e.command("santa-admin")
        assert stamp in panel.text and stamp in text_of(e.hub)
        form = await e.discord.press(e.owner, panel, "Set Time")
        answer = await e.discord.submit(e.owner, form, "whenever")
        assert "20:00" in answer.text and e.store.get("deliver_at") == due.isoformat()
        await e.discord.press(e.owner, panel, "Cancel Time")
        assert e.store.get("deliver_at") == "" and "Cancelled" in panel.text

        for who in e.players[:2]:
            await e.send_gift(who)
        await e.discord.press(e.owner, panel, "Post Now")
        assert all(p.name in panel.text for p in e.players[2:]) and not e.discord.thread_names, "lists who is missing"
        await e.discord.press(e.owner, panel, "Post now")
        assert len(e.discord.thread_names) == 4 and "Posted 2 of 2" in panel.text
        assert "Waiting to be posted: **0**" in panel.text and "4 of 4" in panel.text and "0 of 2" in panel.text

        await e.discord.press(e.owner, panel, "Reveal")
        await e.discord.press(e.owner, panel, "Reveal everything")
        assert e.store.phase() == db.REVEALED and "Revealed" in panel.text

        await e.discord.press(e.owner, panel, "Reset")
        await e.discord.press(e.owner, panel, "Erase the event")
        assert not e.store.people() and "Erased" in panel.text and enabled(panel) == {"refresh"}

    run(monkeypatch, tmp_path, scenario)


def test_cancelling_in_the_command_center_changes_nothing(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        panel = await e.command("santa-admin")
        for button in ("Shuffle", "Reset"):
            await e.discord.press(e.owner, panel, button)
            await e.discord.press(e.owner, panel, "Cancel")
            assert "Nothing changed" in panel.text and "shuffle" in enabled(panel), "the panel comes back"
        assert e.store.phase() == db.SIGNUP and len(e.store.people()) == 4

    run(monkeypatch, tmp_path, scenario)


def test_an_old_panel_cannot_act_out_of_turn(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        old = await e.command("santa-admin")
        stale = {**old.message}
        await e.shuffle()
        pairs = {p["user_id"]: p["recipient_id"] for p in e.store.people()}
        reply = await e.discord.press(e.owner, {**stale}, "Shuffle")
        assert "already happened" in reply.text and not reply.asks_to_confirm
        removed = await e.discord.choose(e.owner, {**stale}, ADMIN + "remove", e.players[0])
        assert "Nothing changed" in removed.text
        assert {p["user_id"]: p["recipient_id"] for p in e.store.people()} == pairs

    run(monkeypatch, tmp_path, scenario)


def test_the_command_center_and_hub_work_after_a_restart(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        panel = await e.command("santa-admin")
        await e.bot.close()
        await e.start()
        await e.discord.press(e.owner, panel, "Refresh")
        assert "Stage: **gifting**" in panel.text
        sent = await e.send_gift(e.players[0])
        assert "Wrapped" in sent.text
        card_owner = e.recipient_of(e.players[0])
        await e.threads()
        rated = await e.rate(card_owner, e.thread(card_owner)[0], 4)
        assert rated.kind == "update"

    run(monkeypatch, tmp_path, scenario)


# ---- removing someone -------------------------------------------------------------------------------------------------

def test_someone_who_left_the_server_is_removed_by_name(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        gone, bob = e.players[:2]           # leaving doesn't matter: the box suggests sign-ups, not server members
        assert await e.discord.suggest(e.owner, "santa-remove", "member", "ali") == [{"name": gone.name, "value": str(gone.id)}]
        assert len(await e.discord.suggest(e.owner, "santa-remove", "member", "")) == 4
        for who in (e.cohost, bob):
            assert await e.discord.suggest(who, "santa-remove", "member", "") == [], "only the owner sees the list"
        typed = await e.command("santa-remove", member=bob.name)
        assert "suggestion" in typed.text and e.store.person(bob.id)
        done = await e.command("santa-remove", member=str(gone.id))
        assert done.ephemeral and f"Removed **{gone.name}**" in done.text and e.store.person(gone.id) is None
        panel = await e.command("santa-admin")
        menu = panel.message["components"][-1]["components"][0]
        assert "/santa-remove" in menu["placeholder"] and len(menu["placeholder"]) <= 150
        await e.register(gone)
        await e.shuffle()
        late = await e.command("santa-remove", member=str(bob.id))
        assert "shuffle already happened" in late.text and e.store.person(bob.id)

    run(monkeypatch, tmp_path, scenario)


def test_name_suggestions_stay_inside_discords_limit(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        for n in range(40):
            e.store.register(10**17 + n, f"Member {n:02d} " + "x" * 120, f"Alias {n}", "", "likes", "", top10="ten")
        offered = await e.discord.suggest(e.owner, "santa-remove", "member", "member")
        assert len(offered) == 25 and all(len(c["name"]) <= 100 for c in offered)

    run(monkeypatch, tmp_path, scenario)


# ---- channels that would break the event -----------------------------------------------------------------------------

def test_a_forum_that_requires_tags_is_refused(monkeypatch, tmp_path):
    async def scenario(e):
        e.bot.get_channel(FORUM)._flags = discord.ChannelFlags(require_tag=True).value
        reply = await e.open_hub()
        assert "tag" in reply.text and reply.ephemeral and channels(e) == ("", "") and not e.discord.posts

    run(monkeypatch, tmp_path, scenario)


def test_the_forum_cannot_change_once_threads_are_open(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.send_gift(e.players[0])
        await e.threads()
        refused = await e.open_hub(forum=e.discord.test_forum)
        assert "already open" in refused.text and not refused.asks_to_confirm
        assert channels(e) == (str(HUB), str(FORUM))
        ask = await e.open_hub(e.discord.test_channel, e.discord.forum)
        await e.discord.press(e.owner, ask, "Move the event")
        assert channels(e) == (str(OTHER_CHANNEL), str(FORUM)), "the announcements channel can still move"

    run(monkeypatch, tmp_path, scenario)


def test_a_deleted_forum_can_be_replaced(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.send_gift(e.players[0])
        await e.threads()
        e.bot.get_channel(FORUM).guild._remove_channel(e.bot.get_channel(FORUM))
        ask = await e.open_hub(forum=e.discord.test_forum)
        await e.discord.press(e.owner, ask, "Move the event")
        assert channels(e) == (str(HUB), str(TEST_FORUM))

    run(monkeypatch, tmp_path, scenario)


def test_threads_that_open_while_a_move_is_being_confirmed_stop_it(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.send_gift(e.players[0])
        ask = await e.open_hub(e.discord.test_channel, e.discord.test_forum)
        await e.santa.release()                              # a set posting time arrives
        await e.discord.press(e.owner, ask, "Move the event")
        assert "already open" in ask.text and channels(e) == (str(HUB), str(FORUM))

    run(monkeypatch, tmp_path, scenario)


# ---- slow or half-finished actions ------------------------------------------------------------------------------------

def test_a_reveal_that_stops_partway_says_what_is_already_visible(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        for n in range(80):
            e.store.register(10**17 + n, f"Member {n:02d} " + "x" * 25, f"Alias {n} " + "y" * 18, "", "likes", "", top10="ten")
        e.store.shuffle()
        e.discord.room[HUB] = 1                          # the reveal is longer than one message
        panel = await e.reveal()
        assert "stopped partway" in panel.text and "1 of" in panel.text and "visible" in panel.text
        assert "Nothing was revealed" not in panel.text and e.store.phase() == db.GIFTING
        e.discord.room.clear()
        assert "Revealed" in (await e.reveal()).text and e.store.phase() == db.REVEALED

    run(monkeypatch, tmp_path, scenario)


def test_the_panel_hides_its_buttons_while_it_sends(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        panel = await e.command("santa-admin")
        for button, said in (("Remind", "Reminded 4"), ("Check DMs", "worked")):
            pressed = await e.discord.press(e.owner, panel, button)
            assert pressed.first["content"] == "Working..." and not pressed.first["components"], button
            assert said in panel.text and "refresh" in enabled(panel), "the buttons come back"

    run(monkeypatch, tmp_path, scenario)


def test_messages_are_never_sent_twice_by_overlapping_runs(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        counts = {p.id: len(dms(e, p)) for p in e.players}
        e.discord.slow = True
        results = await asyncio.gather(e.santa.do_remind(), e.santa.do_remind(), e.santa.do_check_dms())
        assert "Reminded 4" in results[0] and all("still being sent" in r for r in results[1:]), results
        assert all(len(dms(e, p)) == counts[p.id] + 1 for p in e.players)
        e.store.set_dm(e.players[0].id, False)
        results = await asyncio.gather(e.santa.do_check_dms(), e.santa.do_check_dms(), e.santa.do_remind())
        assert "reached 1" in results[0] and all("still being sent" in r for r in results[1:]), results
        assert "Reminded 4" in await e.santa.do_remind(), "free again afterwards"

    run(monkeypatch, tmp_path, scenario)


# ---- restoring from a backup -------------------------------------------------------------------------------------------

def pairs(e):
    return {p["user_id"]: p["recipient_id"] for p in e.store.people()}


async def an_event_then_a_reset(e):
    """A running event with one gift sent and a posting time set, then erased. Returns its matches."""
    await e.matched()
    await e.send_gift(e.players[0], "Mushishi")
    await e.threads("20:00")
    before = pairs(e)
    ask = await e.ask("Reset")
    await e.discord.press(e.owner, ask, "Erase the event")
    return before


def test_restore_uses_the_newest_backup_that_has_sign_ups(monkeypatch, tmp_path):
    async def scenario(e):
        before = await an_event_then_a_reset(e)
        await e.santa.backup("after the reset")                      # newer, and empty
        other = db.Store(str(tmp_path / "someone-elses.db"))         # a good backup, but not one the bot sent
        for n in range(1, 8):
            other.register(n, f"user{n}", f"Elf {n}", "", "likes", "", top10="ten")
        e.discord.sent_to_bot(e.owner, "santa-backup-99999999-000000.db", other.snapshot())
        other.close()
        old_hub = e.discord.messages[HUB]
        reply = await e.command("santa-restore")
        assert reply.asks_to_confirm and "4 sign-ups" in reply.text and reply.ephemeral
        assert not e.store.people(), "asks first"
        await e.discord.press(e.owner, reply, "Restore this backup")
        assert "Restored" in reply.text and pairs(e) == before and e.store.phase() == db.GIFTING
        assert e.store.gift_from(e.players[0].id)["anime"] == "Mushishi"
        assert e.store.get("deliver_at") == "" and "posting time" in reply.text, "nothing posts by surprise"
        assert buttons(old_hub[int(e.store.get("hub_message_id"))]) == ["santa:match", "santa:gift"], "its hub is back"
        sent = await e.send_gift(e.players[1])
        assert "Wrapped" in sent.text
        assert db.inspect(e.backups()[-1][2])["people"] == 4, "the newest backup is the restored event again"

    run(monkeypatch, tmp_path, scenario)


def test_restore_after_the_server_is_wiped(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        before = pairs(e)
        await e.bot.close()
        (tmp_path / "santa.db").unlink()
        await e.start()
        assert not e.store.people()
        reply = await restore(e)
        assert "Restored" in reply.text and pairs(e) == before

    run(monkeypatch, tmp_path, scenario)


def test_restore_from_an_attached_file_and_a_backup_of_what_was_there(monkeypatch, tmp_path):
    async def scenario(e):
        before = await an_event_then_a_reset(e)
        wanted = next(d for d in e.backups() if "before reset" in d[0])[2]
        await e.signed_up()
        await e.register(e.players[0], "Brand New")
        sent = len(e.backups())
        reply = await restore(e, File("santa-backup-keep.db", wanted))
        assert "Restored" in reply.text and pairs(e) == before
        newer = e.backups()[sent:]
        assert "before restore" in newer[0][0]
        copy = tmp_path / "was.db"
        copy.write_bytes(newer[0][2])
        assert db.Store(str(copy)).person(e.players[0].id)["codename"] == "Brand New"

    run(monkeypatch, tmp_path, scenario)


def test_restore_closes_the_hub_it_replaces(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        saved = e.store.snapshot()
        first = e.hub
        ask = await the_test_channels(e)
        await e.discord.press(e.owner, ask, "Move the event")
        second = hub_in(e, OTHER_CHANNEL)
        await restore(e, File("santa-backup-1.db", saved))
        assert e.hub["id"] == first["id"] and buttons(e.hub) == ["santa:register"]
        assert not buttons(second) and "moved" in text_of(second)

    run(monkeypatch, tmp_path, scenario)


def test_restore_says_when_the_hub_is_gone(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        saved = e.store.snapshot()
        del e.discord.messages[HUB][int(e.hub["id"])]
        reply = await restore(e, File("santa-backup-1.db", saved))
        assert "Restored" in reply.text and "santa-start" in reply.text

    run(monkeypatch, tmp_path, scenario)


def test_restore_changes_nothing_unless_it_can_do_it_safely(monkeypatch, tmp_path):
    async def scenario(e):
        nothing = await restore(e)
        assert "found no" in nothing.text.lower()
        await e.matched()
        saved, before = e.store.snapshot(), pairs(e)
        bad = await restore(e, File("notes.db", b"hello" * 100))
        assert "can't use" in bad.text and not bad.asks_to_confirm and pairs(e) == before
        huge = await restore(e, File("santa-backup-big.db", b"x" * (9 * 1024 * 1024)))
        assert "too large" in huge.text
        cancel = await restore(e, File("santa-backup-1.db", saved), confirm=False)
        await e.discord.press(e.owner, cancel, "Cancel")
        assert pairs(e) == before
        e.discord.closed_dms = True
        blocked = await restore(e, File("santa-backup-1.db", saved))
        assert "nothing was changed" in blocked.text.lower() and pairs(e) == before

    run(monkeypatch, tmp_path, scenario)


def test_a_restore_waits_for_a_posting_to_finish(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        saved = e.store.snapshot()
        await e.everyone_sends()
        e.discord.slow = True
        posting, restoring = await asyncio.gather(e.santa.release(), e.santa.do_restore(saved))
        assert "Posted 4 of 4" in posting and "Restored" in restoring
        assert not e.store.opened() and all(p["thread_id"] is None for p in e.store.people()), "restored after posting"

    run(monkeypatch, tmp_path, scenario)
