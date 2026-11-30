"""Whole Secret Santa events on the real bot and the real Discord library (see pretend_discord.py)."""
import asyncio
from datetime import datetime, timedelta, timezone

import santa_db as db
from pretend_discord import FORUM, HUB, PretendDiscord, boxes, buttons, text_of

NAMES = ["Alice", "Bob", "Carol", "Dave"]
CODENAMES = {"Alice": "Snow Fox", "Bob": "Tinsel Ninja", "Carol": "Cocoa Ghost", "Dave": "Pine Wizard"}
PICKS = "Frieren\nBleach\nMonster"
SEEN, ACCEPT, GUESS = "Already Seen It", "Accept", "Guess My Santa"


class Event:
    """The running bot, its owner (who organises and doesn't play) and four members."""

    def __init__(self, monkeypatch, tmp_path):
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        self.discord = PretendDiscord(monkeypatch)
        self.owner = self.discord.owner
        self.players = [self.discord.person(n) for n in NAMES]
        self.cohost = self.discord.person("Cohost", staff=True)

    async def start(self):
        from bot import PredictionBot
        self.bot = PredictionBot()
        await self.discord.connect(self.bot)
        return self

    @property
    def santa(self):
        return self.bot.get_cog("Santa")

    @property
    def store(self):
        return self.santa.store

    @property
    def hub(self):
        return self.discord.messages[HUB][int(self.store.get("hub_message_id"))]

    def hub_posts(self, since=0):
        return [text_of(m) for channel, m, _ in self.discord.posts[since:] if channel == HUB]

    def thread(self, person):
        """The messages in the thread made for this person."""
        return list(self.discord.messages.get(self.store.person(person.id)["thread_id"], {}).values())

    def backups(self):
        """The Santa backups the owner has been DMed (the check-in DMs are not backups)."""
        return [d for d in self.discord.dms.get(self.owner.id, []) if d[1] and d[1].startswith("santa-backup-")]

    async def command(self, name, who=None, **options):
        return await self.discord.command(who or self.owner, name, **options)

    async def ask(self, button):
        """Opens the command center and presses a button, leaving whatever it asks on screen."""
        panel = await self.command("santa-admin")
        await self.discord.press(self.owner, panel, button)
        return panel

    async def admin(self, button, confirm=None):
        """Presses a command center button, and its confirmation if it asks. Returns the panel as it ends up."""
        panel = await self.ask(button)
        if confirm and panel.asks_to_confirm:
            await self.discord.press(self.owner, panel, confirm)
        return panel

    async def shuffle(self):
        return await self.admin("Shuffle", "Shuffle now")

    async def reveal(self):
        return await self.admin("Reveal", "Reveal everything")

    async def threads(self, when=None):
        """Posts what's waiting now, or with `when` sets (or cancels) the posting time."""
        if when is None:
            return await self.admin("Post Now", "Post now")
        if when == "cancel":
            return await self.admin("Cancel Time")
        panel = await self.command("santa-admin")
        form = await self.discord.press(self.owner, panel, "Set Time")
        await self.discord.submit(self.owner, form, when)
        return panel

    async def open_hub(self, announcements=None, forum=None):
        return await self.command("santa-start", announcements=announcements or self.discord.hub_channel,
                                  forum=forum or self.discord.forum)

    async def register(self, who, codename=None, likes="romance", dislikes="horror"):
        form = await self.discord.press(who, self.hub, "santa:register")
        return await self.discord.submit(who, form, codename or CODENAMES[who.name], f"{who.name[::-1]} {likes}", dislikes)

    async def signed_up(self):
        await self.open_hub()
        for who in self.players:
            await self.register(who)

    async def matched(self):
        await self.signed_up()
        return await self.shuffle()

    def recipient_of(self, santa):
        rid = self.store.match(santa.id)["user_id"]
        return next(p for p in self.players if p.id == rid)

    def someone_else(self, *not_these):
        return next(p for p in self.players if p not in not_these)

    async def send_gift(self, santa, picks=PICKS, note="enjoy", guess=None):
        form = await self.discord.press(santa, self.hub, "santa:gift")
        values = [picks, note]
        if len(boxes(form)) == 3:                    # the guess is only asked for before the threads open
            values.append(guess or self.someone_else(santa))
        return await self.discord.submit(santa, form, *values)

    async def everyone_sends(self):
        for who in self.players:
            await self.send_gift(who)

    async def guess_santa(self, who, thread_message, guess):
        form = await self.discord.press(who, thread_message, GUESS)
        return await self.discord.submit(who, form, guess)


def run(monkeypatch, tmp_path, scenario):
    async def main():
        event = await Event(monkeypatch, tmp_path).start()
        try:
            await scenario(event)
        finally:
            await event.bot.close()

    asyncio.run(main())


def mentions_all_players(text, event):
    return all(f"<@{p.id}>" in text for p in event.players)


# ---- living in the same bot ---------------------------------------------------------------------------------------------

def test_santa_is_added_beside_the_prediction_commands_with_its_own_database(monkeypatch, tmp_path):
    async def scenario(e):
        commands = e.bot.tree.get_commands()
        names = {c.name for c in commands}
        santa = {n for n in names if n.startswith("santa-")}
        assert santa == {"santa-start", "santa-admin", "santa-status", "santa-remove", "santa-help"}
        assert {"pick", "end-week", "reset", "help"} <= names and len(names) == 28
        for c in commands:
            payload = c.to_dict(e.bot.tree)
            assert len(payload["description"]) <= 100
            assert all(len(o["description"]) <= 100 for o in payload.get("options", [])), c.name
        assert (tmp_path / "santa.db").exists() and (tmp_path / "prediction.db").exists()
        await e.matched()
        form = await e.discord.press(e.players[0], e.hub, "santa:gift")
        assert [b["type"] for b in boxes(form)] == [4, 4, 5], "picks, note, and a member picker for the guess"
        assert len(form.modal["title"]) <= 45
        assert all(len(c["label"]) <= 45 for c in form.modal["components"])

    run(monkeypatch, tmp_path, scenario)


def test_a_broken_santa_database_never_stops_the_prediction_bot(monkeypatch, tmp_path):
    (tmp_path / "santa.db").write_bytes(b"this is not a database" * 100)

    async def scenario(e):
        names = {c.name for c in e.bot.tree.get_commands()}
        assert e.santa is None and "pick" in names and len(names) == 23
        assert (tmp_path / "santa.db").read_bytes().startswith(b"this is not"), "left alone for the owner to look at"

    run(monkeypatch, tmp_path, scenario)


def test_only_the_owner_can_run_santa_commands_even_hosts_cannot(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        before = len(e.discord.posts)
        for who in (e.cohost, e.players[0]):
            start = {"announcements": e.discord.test_channel, "forum": e.discord.test_forum}
            for command, options in (("santa-start", start), ("santa-admin", {}),
                                     ("santa-remove", {"member": str(e.players[1].id)})):
                refused = await e.command(command, who=who, **options)
                assert "Only the bot's owner" in refused.text and refused.ephemeral, (who.name, command)
        assert len(e.discord.posts) == before and e.store.phase() == db.SIGNUP

    run(monkeypatch, tmp_path, scenario)


# ---- hub, sign-up and picks ------------------------------------------------------------------------------------------

def test_the_hub_follows_the_stage(monkeypatch, tmp_path):
    async def scenario(e):
        reply = await e.open_hub()
        assert reply.ephemeral and e.discord.pins == [int(e.hub["id"])]
        assert buttons(e.hub) == ["santa:register"]
        await e.signed_up()
        await e.shuffle()
        assert buttons(e.hub) == ["santa:match", "santa:gift"]

    run(monkeypatch, tmp_path, scenario)


def test_signing_up_is_private_announced_without_a_ping_and_can_be_edited(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        alice, bob = e.players[:2]
        before = len(e.discord.posts)
        reply = await e.register(alice)
        assert reply.ephemeral and "Snow Fox" in reply.text
        (_, announcement, body), = e.discord.posts[before:]
        assert f"<@{alice.id}>" in announcement["content"] and "Snow Fox" not in announcement["content"]
        assert body["allowed_mentions"] == {"parse": []}, "announced, not pinged"

        form = await e.discord.press(alice, e.hub, "santa:register")
        assert [b.get("value") for b in boxes(form)] == ["Snow Fox", "ecilA romance", "horror"]
        await e.discord.submit(alice, form, "Snow Leopard")
        assert e.store.person(alice.id)["codename"] == "Snow Leopard" and len(e.discord.posts) == before + 1

        taken = await e.register(bob, "snow leopard")
        assert "taken" in taken.text and e.store.person(bob.id) is None
        retry = await e.discord.press(bob, e.hub, "santa:register")
        assert boxes(retry)[1]["value"] == "boB romance", "a refused form keeps what was typed"

    run(monkeypatch, tmp_path, scenario)


def test_the_owner_can_remove_someone_before_the_shuffle(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        reply = await e.command("santa-remove", member=str(e.players[0].id))
        assert "Removed" in reply.text and e.store.person(e.players[0].id) is None

    run(monkeypatch, tmp_path, scenario)


def test_picks_are_typed_one_per_line_and_a_refused_form_keeps_everything(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        guess = e.someone_else(santa)
        refused = await e.send_gift(santa, "Frieren\nBleach", guess=guess)
        assert "three to five" in refused.text.lower() and e.store.gift_from(santa.id) is None
        form = await e.discord.press(santa, e.hub, "santa:gift")
        picks, note, picker = boxes(form)
        assert picks["value"] == "Frieren\nBleach" and note["value"] == "enjoy"
        assert [int(d["id"]) for d in picker["default_values"]] == [guess.id]
        own = await e.send_gift(santa, guess=santa)
        assert "Guess" in own.text and e.store.gift_from(santa.id) is None
        done = await e.send_gift(santa, "3-gatsu no Lion\n2) 86\n\n3. Re:Zero\n  4. Nana  ", guess=guess)
        assert done.ephemeral and "Wrapped" in done.text
        assert db.picks_of(e.store.gift_from(santa.id)) == ["3-gatsu no Lion", "86", "Re:Zero", "Nana"]
        card = await e.discord.press(santa, e.hub, "santa:match")
        assert guess.name in card.text and "3-gatsu no Lion" in card.text

    run(monkeypatch, tmp_path, scenario)


# ---- a whole event -------------------------------------------------------------------------------------------------------

def test_a_whole_event(monkeypatch, tmp_path):
    async def scenario(e):
        owner_replies = []
        await e.signed_up()
        before = len(e.discord.posts)
        owner_replies.append(await e.shuffle())
        (notice,) = e.hub_posts(before)
        assert mentions_all_players(notice, e)

        santa = e.players[0]
        recipient = e.recipient_of(santa)
        view = await e.discord.press(santa, e.hub, "santa:match")
        entry = e.store.person(recipient.id)
        assert view.ephemeral and entry["codename"] in view.text and entry["likes"] in view.text and "horror" in view.text
        assert recipient.name not in view.text and str(recipient.id) not in view.text, "blind until the threads open"

        quiet = len(e.discord.posts)
        for who in e.players:
            guess = recipient if who is santa else e.someone_else(who, e.recipient_of(who))
            sent = await e.send_gift(who, guess=guess)
            assert sent.ephemeral and "Wrapped" in sent.text
        assert len(e.discord.posts) == quiet, "sending a gift must not post anything"
        await e.santa.tick(datetime.now(timezone.utc) + timedelta(days=30))
        assert len(e.discord.posts) == quiet and not e.discord.thread_names, "nothing opens unless the owner triggers it"

        status = await e.command("santa-admin")
        owner_replies.append(status)
        assert "4 of 4" in status.text and "Waiting to be posted: **4**" in status.text

        opened = await e.threads()
        owner_replies.append(opened)
        assert "Posted 4 of 4" in opened.text
        assert list(e.discord.thread_names.values()) == [f"{n} ({CODENAMES[n]})" for n in NAMES], "in name order"
        (ping,) = e.hub_posts(quiet)
        assert mentions_all_players(ping, e) and f"<#{FORUM}>" in ping
        assert f"<#{FORUM}>" in text_of(e.hub) and buttons(e.hub) == ["santa:match", "santa:gift"]

        (card,) = e.thread(recipient)
        text = text_of(card)
        assert f"<@{recipient.id}>" in text and "Frieren" in text and "Bleach" not in text and "enjoy" in text
        assert santa.name not in text and str(santa.id) not in text, "the Santa stays anonymous"
        assert "react" in text.lower(), "the thread warns Santas that reacting shows their name"
        sent_body = next(b for c, m, b in e.discord.posts if m["id"] == card["id"])
        assert sent_body["allowed_mentions"]["parse"] == ["users"]

        unmasked = await e.discord.press(santa, e.hub, "santa:match")
        thread_id = e.store.person(recipient.id)["thread_id"]
        assert recipient.name in unmasked.text and f"<#{thread_id}>" in unmasked.text

        for custom in (ACCEPT, SEEN, GUESS):
            nosy = await e.discord.press(santa, card, custom)
            assert nosy.kind == "reply" and nosy.ephemeral and "Only" in nosy.text, custom
        assert "Frieren" in text_of(card), "someone else pressing must not change the post"

        old = dict(card)
        second = await e.discord.press(recipient, card, SEEN)
        assert second.kind == "update" and "Bleach" in text_of(card) and "Frieren" in text_of(card)
        await e.discord.press(recipient, old, SEEN)                         # a second press of the first button
        assert "Bleach" in text_of(card) and e.store.gift_to(recipient.id)["current"] == 2, "no pick is skipped"
        await e.discord.press(recipient, card, SEEN)
        await e.discord.press(recipient, card, SEEN)
        assert "seen all" in text_of(card).lower() and buttons(card) == [f"santa:guess:{recipient.id}"]

        status = await e.command("santa-admin")
        assert f"Seen them all, waiting for new picks: {santa.name}" in status.text
        told = await e.discord.press(santa, e.hub, "santa:match")
        assert "seen all" in told.text
        quiet = len(e.discord.posts)
        again = await e.send_gift(santa, "Mushishi\nNana\nPluto")
        assert "Wrapped" in again.text and len(e.discord.posts) == quiet, "new picks wait for the owner too"
        released = await e.threads()
        owner_replies.append(released)
        assert "Posted 1 of 1" in released.text and len(e.discord.thread_names) == 4, "same thread, new post"
        assert len(e.discord.posts) == quiet + 1, "no second all-ping"
        old_card, new_card = e.thread(recipient)
        assert "Mushishi" in text_of(new_card)
        stale = await e.discord.press(recipient, old, SEEN)                  # a button for the picks that were replaced
        assert stale.ephemeral and "out of date" in stale.text and e.store.gift_to(recipient.id)["current"] == 1
        accepted = await e.discord.press(recipient, new_card, ACCEPT)
        assert accepted.kind == "update" and "Mushishi" in text_of(new_card)
        assert buttons(new_card) == [f"santa:guess:{recipient.id}"]
        assert "Nothing is waiting" in (await e.threads()).text

        guessed = await e.guess_santa(recipient, new_card, santa)
        assert guessed.ephemeral and santa.name in guessed.text
        for other in e.players:
            if other is not recipient:
                await e.guess_santa(other, e.thread(other)[0], e.someone_else(other, next(
                    s for s in e.players if e.recipient_of(s) is other)))

        secrets = "\n".join(e.hub_posts()) + "\n".join(r.text for r in owner_replies)
        assert not [s for s in CODENAMES.values() if s in secrets], "no codename in hub posts or owner replies"
        assert not [n for _, m, _ in e.discord.posts for n in m.get("files_sent", []) if n.startswith("santa")]
        assert not [d for uid, sent in e.discord.dms.items() if uid != e.owner.id for d in sent if d[1]], "no files to members"

        ask = await e.ask("Reveal")
        assert e.store.phase() == db.GIFTING
        before = len(e.discord.posts)
        await e.discord.press(e.owner, ask, "Reveal everything")
        assert "Revealed" in ask.text
        listing = "\n".join(e.hub_posts(before))
        assert f"**{santa.name}** → {CODENAMES[recipient.name]} is **{recipient.name}**" in listing
        assert "Mushishi" in listing
        assert f"Santa guessed {recipient.name} ✅" in listing and "❌" in listing
        assert f"{recipient.name} guessed {santa.name} ✅" in listing
        assert f"🏆 Santas who guessed right: **{santa.name}**" in listing.splitlines()
        assert f"🕵️ Found their Santa: **{recipient.name}**" in listing.splitlines()
        last = text_of(e.thread(recipient)[-1])
        assert f"<@{santa.id}>" in last and "right" in last
        assert e.store.phase() == db.REVEALED and not buttons(e.hub)
        over = await e.discord.press(recipient, new_card, GUESS)
        assert "over" in over.text

    run(monkeypatch, tmp_path, scenario)


# ---- opening the threads ---------------------------------------------------------------------------------------------

def test_missing_picks_are_listed_to_the_owner_before_anything_opens(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        ready, late = e.players[0], e.players[1:]
        await e.send_gift(ready)
        quiet = len(e.discord.posts)
        ask = await e.ask("Post Now")
        assert ask.ephemeral and all(p.name in ask.text for p in late) and ready.name not in ask.text.split(":", 1)[1]
        assert not e.discord.thread_names, "nothing opens until confirmed"
        await e.discord.press(e.owner, ask, "Cancel")
        assert not e.discord.thread_names and len(e.discord.posts) == quiet and not e.store.opened()

        await e.threads()
        assert len(e.discord.thread_names) == 1
        sent = await e.send_gift(late[0])
        assert "guess" in sent.text.lower() and e.store.person(late[0].id)["guess_id"] is None
        await e.threads()
        assert len(e.discord.thread_names) == 2

    run(monkeypatch, tmp_path, scenario)


def test_the_owner_sets_a_time_for_opening(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        await e.send_gift(santa)
        bad = await e.threads("tomorrow-ish")
        assert "20:00" in bad.text and e.store.get("deliver_at") == ""

        reply = await e.threads("20:00")
        due = datetime.fromisoformat(e.store.get("deliver_at"))
        stamp = f"<t:{int(due.timestamp())}:f>"
        assert stamp in reply.text and stamp in text_of(e.hub), "the owner and the hub show the set time"
        assert e.players[1].name in reply.text, "who hasn't sent picks"
        assert stamp in (await e.discord.press(santa, e.hub, "santa:match")).text
        assert stamp in (await e.command("santa-admin")).text

        await e.santa.tick(due - timedelta(minutes=1))
        assert not e.discord.thread_names
        saved = len(e.backups())
        await e.santa.tick(due + timedelta(seconds=30))
        assert len(e.discord.thread_names) == 1 and e.store.get("deliver_at") == ""
        assert stamp not in text_of(e.hub)
        new = e.backups()[saved:]
        assert len(new) == 1 and "Posted 1 of 1" in new[0][0], "the owner is told how it went"
        quiet = len(e.discord.posts)
        await e.santa.tick(due + timedelta(minutes=5))
        assert len(e.discord.posts) == quiet, "once"

    run(monkeypatch, tmp_path, scenario)


def test_a_set_time_can_be_cancelled_or_replaced_by_opening_now(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.everyone_sends()
        await e.threads("20:00")
        due = datetime.fromisoformat(e.store.get("deliver_at"))
        assert "Cancelled" in (await e.threads("cancel")).text
        await e.santa.tick(due + timedelta(days=1))
        assert not e.discord.thread_names
        await e.threads("20:00")
        now = await e.threads()
        assert "Posted 4 of 4" in now.text and e.store.get("deliver_at") == ""

    run(monkeypatch, tmp_path, scenario)


def test_buttons_and_the_set_time_survive_a_restart_and_a_missed_time_is_made_up(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        recipient = e.recipient_of(santa)
        await e.send_gift(santa)
        await e.threads()
        (card,) = e.thread(recipient)
        await e.send_gift(recipient)                                  # still waiting when the bot goes down
        await e.threads("20:00")
        due = datetime.fromisoformat(e.store.get("deliver_at"))
        await e.bot.close()

        await e.start()
        await e.discord.press(recipient, card, SEEN)
        assert "Bleach" in text_of(card)
        guessed = await e.guess_santa(recipient, card, santa)
        assert santa.name in guessed.text
        view = await e.discord.press(santa, e.hub, "santa:match")
        assert CODENAMES[recipient.name] in view.text
        await e.santa.tick(due + timedelta(days=3))
        assert len(e.discord.thread_names) == 2

    run(monkeypatch, tmp_path, scenario)


def test_a_thread_that_fails_to_open_stays_waiting_and_guesses_stay_open(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.everyone_sends()
        e.discord.forbid_channels.add(FORUM)
        failed = await e.threads()
        assert "Posted 0 of 4" in failed.text and "Missing Permissions" in failed.text
        assert not e.store.opened() and len(e.store.ready()) == 4, "nothing was shown, so nothing is locked"
        e.discord.forbid_channels.clear()
        e.discord.fail_after = 2
        partly = await e.threads()
        assert "Posted 2 of 4" in partly.text and e.store.opened() and len(e.store.ready()) == 2
        e.discord.fail_after = None
        rest = await e.threads()
        assert "Posted 2 of 2" in rest.text and len(e.discord.thread_names) == 4

    run(monkeypatch, tmp_path, scenario)


def test_two_openings_at_once_never_make_two_threads(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.everyone_sends()
        e.store.set("forum_id", FORUM)
        e.discord.slow = True
        await asyncio.gather(e.santa.release(), e.santa.release())
        assert len(e.discord.thread_names) == 4

    run(monkeypatch, tmp_path, scenario)


def test_picks_cannot_change_while_threads_are_being_posted(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        await e.send_gift(santa)
        form = await e.discord.press(santa, e.hub, "santa:gift")
        async with e.santa.releasing:
            busy = await e.discord.submit(santa, form, "New\nPicks\nHere")
        assert "being posted" in busy.text and db.picks_of(e.store.gift_from(santa.id))[0] == "Frieren"

    run(monkeypatch, tmp_path, scenario)


def test_a_post_that_missed_an_update_catches_up_on_the_next_press(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        recipient = e.recipient_of(santa)
        await e.send_gift(santa)
        await e.threads()
        (card,) = e.thread(recipient)
        gift = e.store.gift_to(recipient.id)
        assert e.store.reroll(recipient.id, gift["id"], 1) == "next"     # saved, but Discord never showed it
        await e.discord.press(recipient, card, SEEN)
        assert "Choice 2 of 3: **Bleach**" in text_of(card)
        await e.discord.press(recipient, card, ACCEPT)
        assert "Watching **Bleach**" in text_of(card)

    run(monkeypatch, tmp_path, scenario)


def test_buttons_in_an_earlier_events_threads_stay_dead(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        recipient = e.recipient_of(santa)
        await e.send_gift(santa)
        await e.threads()
        (old_card,) = e.thread(recipient)
        ask = await e.ask("Reset")
        await e.discord.press(e.owner, ask, "Erase the event")
        await e.signed_up()
        await e.shuffle()
        await e.everyone_sends()
        await e.threads()
        for custom in (ACCEPT, SEEN, GUESS):
            reply = await e.discord.press(recipient, old_card, custom)
            assert reply.kind == "reply" and "out of date" in reply.text, custom
        assert e.store.person(recipient.id)["santa_guess_id"] is None

    run(monkeypatch, tmp_path, scenario)


def test_a_deleted_thread_is_replaced(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        recipient = e.recipient_of(santa)
        await e.send_gift(santa)
        await e.threads()
        (card,) = e.thread(recipient)
        for _ in range(3):
            await e.discord.press(recipient, card, SEEN)
        old = e.store.person(recipient.id)["thread_id"]
        e.discord.delete_thread(old)
        await e.send_gift(santa, "Mushishi\nNana\nPluto")
        await e.threads()
        assert e.store.person(recipient.id)["thread_id"] != old and "Mushishi" in text_of(e.thread(recipient)[0])

    run(monkeypatch, tmp_path, scenario)


# ---- when things go wrong ------------------------------------------------------------------------------------------------

def test_backups_go_to_the_owner_and_open_as_the_same_event(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        files = e.backups()
        assert files, "a backup follows the shuffle"
        copy = tmp_path / "copy.db"
        copy.write_bytes(files[-1][2])
        restored = db.Store(str(copy))
        pairs = lambda s: {p["user_id"]: p["recipient_id"] for p in s.people()}      # noqa: E731
        assert pairs(restored) == pairs(e.store)
        restored.close()

    run(monkeypatch, tmp_path, scenario)


def test_changes_are_backed_up_at_most_hourly_and_once_more_on_shutdown(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        now = datetime.now(timezone.utc)
        await e.santa.tick(now)
        count = len(e.backups())
        await e.register(e.players[0], "New Name")
        await e.santa.tick(now + timedelta(minutes=30))
        assert len(e.backups()) == count
        await e.santa.tick(now + timedelta(minutes=61))
        assert len(e.backups()) == count + 1
        await e.santa.tick(now + timedelta(hours=5))
        assert len(e.backups()) == count + 1, "nothing changed, nothing sent"
        await e.register(e.players[0], "Another Name")
        await e.bot.close()
        assert len(e.backups()) == count + 2 and "shutdown" in e.backups()[-1][0]

    run(monkeypatch, tmp_path, scenario)


def test_closed_dms_are_reported_and_block_a_reset(monkeypatch, tmp_path):
    async def scenario(e):
        e.discord.closed_dms = True
        reply = await e.matched()
        assert "backup" in reply.text.lower() and e.store.phase() == db.GIFTING
        assert "Backup failed" in (await e.command("santa-admin")).text
        ask = await e.ask("Reset")
        await e.discord.press(e.owner, ask, "Erase the event")
        assert "Nothing was erased" in ask.text and e.store.people()
        e.discord.closed_dms = False
        ask = await e.ask("Reset")
        await e.discord.press(e.owner, ask, "Cancel")
        assert e.store.people(), "cancel changes nothing"
        hub = e.hub
        ask = await e.ask("Reset")
        await e.discord.press(e.owner, ask, "Erase the event")
        assert e.store.phase() == db.SIGNUP and not e.store.people() and "santa-start" in ask.text
        assert not buttons(hub) and "closed" in text_of(hub) and e.store.get("hub_message_id") == ""

    run(monkeypatch, tmp_path, scenario)


def test_a_refused_hub_post_never_loses_the_shuffle_or_half_reveals(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        e.discord.forbid_channels.add(HUB)
        reply = await e.shuffle()
        assert "couldn't post" in reply.text and e.store.phase() == db.GIFTING
        await e.everyone_sends()
        opened = await e.threads()
        assert "Posted 4 of 4" in opened.text and "couldn't post" in opened.text
        ask = await e.ask("Reveal")
        await e.discord.press(e.owner, ask, "Reveal everything")
        assert "Nothing was revealed" in ask.text and e.store.phase() == db.GIFTING
        assert all(len(e.thread(p)) == 1 for p in e.players), "no thread was told either"

    run(monkeypatch, tmp_path, scenario)


def test_a_big_event_stays_inside_discords_limits(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        for n in range(80):
            e.store.register(10**17 + n, f"Member {n} " + "x" * 25, f"Codename {n} " + "y" * 18, "likes", "")
        before = len(e.discord.posts)
        await e.shuffle()
        pings = e.discord.posts[before:]
        assert len(pings) > 1 and all(len(m["content"]) <= 2000 and m["content"].count("<@") <= 100 for _, m, _ in pings)
        assert sum(m["content"].count("<@") for _, m, _ in pings) == 80
        ids = [p["user_id"] for p in e.store.people()]
        for n, uid in enumerate(ids):
            picks = ["*" * 99 + c for c in "abcde"]
            assert e.store.submit(uid, picks, "_" * 500, ids[(n + 1) % len(ids)]) is None
        status = await e.command("santa-admin")
        assert len(status.message["embeds"][0]["description"]) <= 4096
        before = len(e.discord.posts)
        assert "Posted 80 of 80" in (await e.threads()).text
        for _, m, body in e.discord.posts[before:]:
            for em in m.get("embeds", []):
                assert len(em["description"]) <= 4096
        assert all(len(n) <= 100 for n in e.discord.thread_names.values())
        ask = await e.ask("Reveal")
        before = len(e.discord.posts)
        await e.discord.press(e.owner, ask, "Reveal everything")
        pages = [em["description"] for c, m, _ in e.discord.posts[before:] if c == HUB for em in m["embeds"]]
        assert len(pages) > 1 and all(len(p) <= 4096 for p in pages)
        assert sum(p.count("→") for p in pages) == 80
        assert sum(p.count("Santa guessed") for p in pages) == 80, "no entry is cut off"

    run(monkeypatch, tmp_path, scenario)
