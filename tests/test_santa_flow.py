"""Whole Secret Santa events on the real bot and the real Discord library (see pretend_discord.py)."""
import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import santa_db as db
import santa_ui
from pretend_discord import FORUM, HUB, OTHER_CHANNEL, WELCOME, PretendDiscord, boxes, buttons, text_of, user_payload
from test_santa_rules import first_version

NAMES = ["Alice", "Bob", "Carol", "Dave"]
ALIASES = {"Alice": "Snow Fox", "Bob": "Tinsel Ninja", "Carol": "Cocoa Ghost", "Dave": "Pine Wizard"}
TITLES = {"Alice": "Monster", "Bob": "Mushishi", "Carol": "Odd Taxi", "Dave": "Barakamon"}
CONTACT = "Any issues or clarifications? DM @emperorary"
RATE, GUESS, DM_GIFT = "Rate", "Guess My Santa", "santa:dm:gift"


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

    def posts_in(self, channel_id, since=0):
        return [text_of(m) for channel, m, _ in self.discord.posts[since:] if channel == channel_id]

    def hub_posts(self, since=0):
        return self.posts_in(HUB, since)

    def thread(self, person):
        """The messages in the thread made for this person."""
        return list(self.discord.messages.get(self.store.person(person.id)["thread_id"], {}).values())

    def dm_message(self, who):
        """The newest DM this person got."""
        return self.discord.dm_messages[who.id][-1]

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

    async def open_hub(self, announcements=None, forum=None, welcome=None):
        return await self.command("santa-start", announcements=announcements or self.discord.hub_channel,
                                  welcome=welcome or self.discord.welcome_channel, forum=forum or self.discord.forum)

    async def register(self, who, alias=None, likes="romance", dislikes="horror", link="", top10=None):
        form = await self.discord.press(who, self.hub, "santa:register")
        if top10 is None:
            top10 = "" if link else "Ten placeholder shows"
        return await self.discord.submit(who, form, alias or ALIASES[who.name], link, top10,
                                         f"{who.name[::-1]} {likes}", dislikes)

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

    def santa_of(self, receiver):
        return next(p for p in self.players if self.recipient_of(p) is receiver)

    def someone_else(self, *not_these):
        return next(p for p in self.players if p not in not_these)

    async def send_gift(self, santa, anime="Frieren", note="enjoy", source=None):
        form = await self.discord.press(santa, source or self.hub, DM_GIFT if source else "santa:gift")
        return await self.discord.submit(santa, form, anime, note)

    async def everyone_sends(self):
        for who in self.players:
            await self.send_gift(who, TITLES[who.name])

    async def rate(self, who, thread_message, score):
        form = await self.discord.press(who, thread_message, RATE)
        return await self.discord.submit(who, form, score)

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


def everything(message) -> str:
    """All the words on a message, footers included."""
    return text_of(message) + "\n" + "\n".join((e.get("footer") or {}).get("text", "") for e in message.get("embeds") or [])


# ---- living in the same bot ---------------------------------------------------------------------------------------------

def test_santa_is_added_beside_the_prediction_commands_with_its_own_database(monkeypatch, tmp_path):
    async def scenario(e):
        commands = e.bot.tree.get_commands()
        names = {c.name for c in commands}
        santa = {n for n in names if n.startswith("santa-")}
        assert santa == {"santa-start", "santa-admin", "santa-status", "santa-remove", "santa-help", "santa-restore",
                         "santa-gift", "santa-reroll"}
        assert {"pick", "end-week", "reset", "help"} <= names and len(names) == 31
        for c in commands:
            payload = c.to_dict(e.bot.tree)
            assert len(payload["description"]) <= 100
            assert all(len(o["description"]) <= 100 for o in payload.get("options", [])), c.name
        assert (tmp_path / "santa.db").exists() and (tmp_path / "prediction.db").exists()

    run(monkeypatch, tmp_path, scenario)


def test_every_form_fits_discords_limits(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        forms = [await e.discord.press(e.players[0], e.hub, "santa:register")]
        long_name = e.discord.person("N" * 32)
        e.players.append(long_name)
        for who in e.players:
            await e.register(who, f"Alias {who.id}")
        await e.shuffle()
        forms.append(await e.discord.press(e.santa_of(long_name), e.hub, "santa:gift"))
        await e.threads()
        await e.send_gift(e.santa_of(e.players[0]))
        await e.threads()
        card = e.thread(e.players[0])[-1]
        forms += [await e.discord.press(e.players[0], card, RATE), await e.discord.press(e.players[0], card, GUESS)]
        assert [[b["type"] for b in boxes(f)] for f in forms] == [[4, 4, 4, 4, 4], [4, 4], [3], [5]]
        for form in forms:
            assert len(form.modal["title"]) <= 45 and len(form.modal["components"]) <= 5
            assert all(len(c["label"]) <= 45 and len(c.get("description") or "") <= 100 for c in form.modal["components"])
        assert [o["value"] for o in boxes(forms[2])[0]["options"]] == [str(n) for n in range(1, 11)]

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
            start = {"announcements": e.discord.test_channel, "welcome": e.discord.test_channel,
                     "forum": e.discord.test_forum}
            for command, options in (("santa-start", start), ("santa-admin", {}), ("santa-restore", {}),
                                     ("santa-remove", {"member": str(e.players[1].id)}),
                                     ("santa-reroll", {"member": str(e.players[1].id)})):
                refused = await e.command(command, who=who, **options)
                assert "Only the bot's owner" in refused.text and refused.ephemeral, (who.name, command)
        assert len(e.discord.posts) == before and e.store.phase() == db.SIGNUP

    run(monkeypatch, tmp_path, scenario)


# ---- hub, sign-up and welcomes ---------------------------------------------------------------------------------------

def test_the_hub_follows_the_stage(monkeypatch, tmp_path):
    async def scenario(e):
        reply = await e.open_hub()
        assert reply.ephemeral and e.discord.pins == [int(e.hub["id"])]
        assert buttons(e.hub) == ["santa:register"]
        await e.signed_up()
        await e.shuffle()
        assert buttons(e.hub) == ["santa:match", "santa:gift"]

    run(monkeypatch, tmp_path, scenario)


def test_signing_up_is_private_and_welcomed_in_its_own_channel_with_a_tag(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        alice, bob = e.players[:2]
        before = len(e.discord.posts)
        reply = await e.register(alice, link="anilist.co/user/alice")
        assert reply.ephemeral and "Snow Fox" in reply.text
        ((channel, welcome, body),) = e.discord.posts[before:]
        assert channel == WELCOME and f"<@{alice.id}>" in welcome["content"] and "Snow Fox" not in everything(welcome)
        assert body["allowed_mentions"] == {"parse": [], "users": [alice.id]}, "tags the person who joined, nobody else"
        line = welcome["content"].splitlines()[0]
        assert line in [w.format(name=f"<@{alice.id}>") for w in santa_ui.WELCOMES]

        form = await e.discord.press(alice, e.hub, "santa:register")
        assert [b.get("value") for b in boxes(form)] == [
            "Snow Fox", "https://anilist.co/user/alice", None, "ecilA romance", "horror"]
        await e.discord.submit(alice, form, "Snow Leopard")
        assert e.store.person(alice.id)["codename"] == "Snow Leopard" and len(e.discord.posts) == before + 1

        taken = await e.register(bob, "snow leopard")
        assert "taken" in taken.text and e.store.person(bob.id) is None
        retry = await e.discord.press(bob, e.hub, "santa:register")
        assert boxes(retry)[3]["value"] == "boB romance", "a refused form keeps what was typed"
        bad = await e.register(bob, link="https://evil.example/me")
        assert "AniList" in bad.text and e.store.person(bob.id) is None

    run(monkeypatch, tmp_path, scenario)


def test_the_welcome_messages_are_the_ten_given_and_vary(monkeypatch, tmp_path):
    assert len(santa_ui.WELCOMES) == len(set(santa_ui.WELCOMES)) == 10
    assert all(w.count("{name}") == 1 and len(w.format(name="<@123456789012345678901>")) < 1900 for w in santa_ui.WELCOMES)
    assert not any("annonymous" in w for w in santa_ui.WELCOMES)

    async def scenario(e):
        await e.open_hub()
        for n in range(40):
            member = e.discord.person(f"Extra{n}")
            await e.register(member, f"Alias {n}")
        lines = {m.splitlines()[0].split("<@")[0] for m in e.posts_in(WELCOME)}
        assert len(lines) >= 4, "picked at random"

    run(monkeypatch, tmp_path, scenario)


def test_the_owner_can_remove_someone_before_the_shuffle(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        reply = await e.command("santa-remove", member=str(e.players[0].id))
        assert "Removed" in reply.text and e.store.person(e.players[0].id) is None

    run(monkeypatch, tmp_path, scenario)


# ---- matches, DMs and gifts ------------------------------------------------------------------------------------------

def test_a_santa_sees_who_they_gift_on_the_hub_and_in_their_dm(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        for who in e.players:
            await e.register(who, link=f"https://anilist.co/user/{who.name}")
        await e.shuffle()
        santa = e.players[0]
        receiver = e.recipient_of(santa)
        view = await e.discord.press(santa, e.hub, "santa:match")
        dm = e.dm_message(santa)
        for text in (view.text, text_of(dm)):
            assert receiver.name in text and f"<@{receiver.id}>" in text
            assert f"https://anilist.co/user/{receiver.name}" in text
            assert e.store.person(receiver.id)["likes"] in text and "horror" in text
            assert ALIASES[receiver.name] not in text, "a Santa must not learn the receiver's own alias"
        assert view.ephemeral and buttons(dm) == [DM_GIFT]

    run(monkeypatch, tmp_path, scenario)


def test_every_dm_carries_a_card_and_a_button_to_send_the_gift(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        await e.send_gift(santa)
        await e.threads()
        panel = await e.command("santa-admin")
        await e.discord.press(e.owner, panel, "Remind")
        received = [m for p in e.players for m in e.discord.dm_messages[p.id]]
        assert len(received) >= 12
        for message in received:
            assert message["embeds"] and buttons(message) == [DM_GIFT], text_of(message)
            assert CONTACT in everything(message)

    run(monkeypatch, tmp_path, scenario)


def test_the_gift_is_sent_from_the_dm_button(monkeypatch, tmp_path):
    async def scenario(e):
        await e.signed_up()
        santa = e.players[0]
        early = await e.discord.press(santa, e.dm_message(santa), DM_GIFT)
        assert early.kind == "reply" and "after the shuffle" in early.text
        await e.shuffle()
        receiver = e.recipient_of(santa)
        dm = e.dm_message(santa)
        form = await e.discord.press(santa, dm, DM_GIFT)
        assert receiver.name in form.modal["title"]
        done = await e.discord.submit(santa, form, "Mushishi", "for quiet evenings")
        assert "Wrapped" in done.text and e.store.gift_from(santa.id)["anime"] == "Mushishi"
        again = await e.discord.press(santa, dm, DM_GIFT)
        assert [b.get("value") for b in boxes(again)] == ["Mushishi", "for quiet evenings"], "editable until posted"
        refused = await e.discord.submit(santa, again, "x" * 100, "kept")
        assert "Wrapped" in refused.text
        await e.threads()
        late = await e.discord.press(santa, dm, DM_GIFT)
        assert "already in their thread" in late.text

    run(monkeypatch, tmp_path, scenario)


def test_a_refused_gift_keeps_what_was_typed(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        refused = await e.send_gift(santa, "   ", "my note")
        assert "one anime" in refused.text and e.store.gift_from(santa.id) is None
        form = await e.discord.press(santa, e.hub, "santa:gift")
        assert boxes(form)[1]["value"] == "my note"

    run(monkeypatch, tmp_path, scenario)


# ---- a whole event -------------------------------------------------------------------------------------------------------

def test_a_whole_event(monkeypatch, tmp_path):
    async def scenario(e):
        owner_replies, member_replies = [], []
        await e.signed_up()
        before = len(e.discord.posts)
        owner_replies.append(await e.shuffle())
        (notice,) = e.hub_posts(before)
        assert mentions_all_players(notice, e)

        santa = e.players[0]
        receiver = e.recipient_of(santa)
        late = e.someone_else(santa, receiver)
        quiet = len(e.discord.posts)
        for who in e.players:
            if who is not late:
                member_replies.append(await e.send_gift(who, TITLES[who.name]))
        assert len(e.discord.posts) == quiet, "sending a gift must not post anything"
        await e.santa.tick(datetime.now(timezone.utc) + timedelta(days=30))
        assert len(e.discord.posts) == quiet and not e.discord.thread_names, "nothing opens unless the owner triggers it"

        status = await e.command("santa-admin")
        owner_replies.append(status)
        assert "3 of 4" in status.text and "Waiting to be posted: **3**" in status.text and "0 of 4" in status.text

        ask = await e.ask("Post Now")
        assert late.name in ask.text and not e.discord.thread_names, "lists who is missing and asks first"
        await e.discord.press(e.owner, ask, "Post now")
        owner_replies.append(ask)
        assert "Posted 3 of 3" in ask.text and "Opened 4" in ask.text
        assert list(e.discord.thread_names.values()) == NAMES, "a thread for everyone, in name order, no alias in sight"
        (ping,) = e.hub_posts(quiet)
        assert mentions_all_players(ping, e) and f"<#{FORUM}>" in ping
        assert f"<#{FORUM}>" in text_of(e.hub)

        (card,) = e.thread(receiver)
        text = text_of(card)
        assert f"<@{receiver.id}>" in text and "A gift from Snow Fox" in text and "Monster" in text
        assert "enjoy" in text and santa.name not in text and f"<@{santa.id}>" not in text, "the Santa stays anonymous"
        assert "react" in text.lower() and buttons(card) == [f"santa:rate:{receiver.id}", f"santa:guess:{receiver.id}"]
        sent_body = next(b for c, m, b in e.discord.posts if m["id"] == card["id"])
        assert sent_body["allowed_mentions"]["parse"] == ["users"]

        waiting_for = e.recipient_of(late)
        (placeholder,) = e.thread(waiting_for)
        assert "on its way" in text_of(placeholder) and not buttons(placeholder)
        assert ALIASES[late.name] not in text_of(placeholder)

        match = await e.discord.press(santa, e.hub, "santa:match")
        member_replies.append(match)
        assert f"<#{e.store.person(receiver.id)['thread_id']}>" in match.text and "react" in match.text

        for custom in (RATE, GUESS):
            nosy = await e.discord.press(santa, card, custom)
            member_replies.append(nosy)
            assert nosy.kind == "reply" and nosy.ephemeral and "Only" in nosy.text, custom

        rated = await e.rate(receiver, card, 6)
        assert rated.kind == "update" and "6/10" in text_of(card)
        await e.rate(receiver, card, 9)
        assert "9/10" in text_of(card) and "6/10" not in text_of(card) and e.store.gift_to(receiver.id)["rating"] == 9
        assert boxes(await e.discord.press(receiver, card, RATE))[0]["options"][8]["default"], "9 is pre-selected"

        quiet = len(e.discord.posts)
        again = await e.send_gift(late, "Pluto")
        assert "Wrapped" in again.text and len(e.discord.posts) == quiet, "a late gift waits for the owner too"
        released = await e.threads()
        owner_replies.append(released)
        assert "Posted 1 of 1" in released.text and len(e.discord.thread_names) == 4, "same thread, new post"
        assert len(e.discord.posts) == quiet + 1, "no second all-ping"
        old_card, new_card = e.thread(waiting_for)
        assert "Pluto" in text_of(new_card) and f"A gift from {ALIASES[late.name]}" in text_of(new_card)
        assert f"<@{waiting_for.id}>" in new_card["content"]
        assert "Nothing was waiting" in (await e.threads()).text

        guessed = await e.guess_santa(receiver, card, santa)
        member_replies.append(guessed)
        assert guessed.ephemeral and santa.name in guessed.text
        wrong = e.someone_else(waiting_for, late)
        member_replies.append(await e.guess_santa(waiting_for, new_card, wrong))

        secrets = "\n".join(e.hub_posts() + e.posts_in(WELCOME)) + "\n".join(r.text for r in owner_replies)
        assert not [s for s in ALIASES.values() if s in secrets], "no alias in channel posts or owner replies"
        assert not [n for _, m, _ in e.discord.posts for n in m.get("files_sent", []) if n.startswith("santa")]
        assert not [d for uid, sent in e.discord.dms.items() if uid != e.owner.id for d in sent if d[1]], "no files to members"

        ask = await e.ask("Reveal")
        assert e.store.phase() == db.GIFTING and "haven't rated" in ask.text
        before = len(e.discord.posts)
        await e.discord.press(e.owner, ask, "Reveal everything")
        assert "Revealed" in ask.text
        listing = "\n".join(e.hub_posts(before))
        assert f"**Snow Fox** was **{santa.name}** → gifted **{receiver.name}**" in listing
        assert "Monster · ⭐ 9/10" in listing and "Pluto · not rated" in listing
        assert f"{receiver.name} guessed {santa.name} ✅" in listing
        assert f"{waiting_for.name} guessed {wrong.name} ❌" in listing
        board = listing.split("Leaderboard")[1].splitlines()
        expected = {p.name: 0 for p in e.players}
        expected[santa.name] += 9
        expected[receiver.name] += 5
        for name, total in expected.items():
            assert any(f"**{name}** — {total} pt" in line for line in board), (name, total, board)
        assert board.index(next(l for l in board if f"**{santa.name}**" in l)) < board.index(
            next(l for l in board if f"**{receiver.name}**" in l)), "best first"
        last = text_of(e.thread(receiver)[-1])
        assert f"<@{santa.id}>" in last and "Snow Fox" in last and "right" in last
        assert e.store.phase() == db.REVEALED and not buttons(e.hub)
        for custom in (RATE, GUESS):
            over = await e.discord.press(receiver, card, custom)
            member_replies.append(over)
            assert "over" in over.text
        member_replies.append(await e.discord.press(santa, e.dm_message(santa), DM_GIFT))

        # every message a member can see says whom to ask
        for _, message, _ in e.discord.posts:
            assert CONTACT in everything(message), everything(message)
        for who in e.players:
            for message in e.discord.dm_messages[who.id]:
                assert CONTACT in everything(message), everything(message)
        for reply in member_replies:
            if reply.kind == "reply":
                assert CONTACT in everything(reply.message), reply.text

    run(monkeypatch, tmp_path, scenario)


# ---- opening the threads ---------------------------------------------------------------------------------------------

def test_every_thread_opens_even_when_no_gift_has_arrived(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        ask = await e.ask("Post Now")
        assert all(p.name in ask.text for p in e.players) and not e.discord.thread_names
        await e.discord.press(e.owner, ask, "Cancel")
        assert not e.discord.thread_names and not e.store.opened()
        done = await e.threads()
        assert "Posted 0 of 0" in done.text and "Opened 4" in done.text and e.store.opened()
        assert all("on its way" in text_of(e.thread(p)[0]) for p in e.players)
        assert "Nothing was waiting" in (await e.threads()).text and len(e.discord.thread_names) == 4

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
        assert e.players[1].name in reply.text, "who hasn't sent a gift"
        assert stamp in (await e.discord.press(santa, e.hub, "santa:match")).text
        assert stamp in (await e.command("santa-admin")).text

        await e.santa.tick(due - timedelta(minutes=1))
        assert not e.discord.thread_names
        saved = len(e.backups())
        await e.santa.tick(due + timedelta(seconds=30))
        assert len(e.discord.thread_names) == 4 and e.store.get("deliver_at") == ""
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
        receiver = e.recipient_of(santa)
        await e.send_gift(santa)
        await e.threads()
        (card,) = e.thread(receiver)
        await e.send_gift(receiver, "Nana")                           # still waiting when the bot goes down
        await e.threads("20:00")
        due = datetime.fromisoformat(e.store.get("deliver_at"))
        dm = e.dm_message(receiver)
        await e.bot.close()

        await e.start()
        await e.rate(receiver, card, 8)
        assert "8/10" in text_of(card)
        guessed = await e.guess_santa(receiver, card, santa)
        assert santa.name in guessed.text
        view = await e.discord.press(santa, e.hub, "santa:match")
        assert receiver.name in view.text
        form = await e.discord.press(receiver, dm, DM_GIFT)
        assert boxes(form)[0]["value"] == "Nana"
        await e.santa.tick(due + timedelta(days=3))
        assert "Nana" in text_of(e.thread(e.recipient_of(receiver))[-1])

    run(monkeypatch, tmp_path, scenario)


def test_a_thread_that_fails_to_open_stays_waiting(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.everyone_sends()
        e.discord.forbid_channels.add(FORUM)
        failed = await e.threads()
        assert "Posted 0 of 4" in failed.text and "Missing Permissions" in failed.text
        assert e.store.get("deliver_at") == "", "only a set-time posting tries again by itself"
        assert not e.store.opened() and len(e.store.ready()) == 4, "nothing was shown"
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
        e.discord.slow = True
        await asyncio.gather(e.santa.release(), e.santa.release())
        assert len(e.discord.thread_names) == 4 and all(len(e.thread(p)) == 1 for p in e.players)

    run(monkeypatch, tmp_path, scenario)


def test_gifts_cannot_change_while_threads_are_being_posted(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        await e.send_gift(santa)
        hub_form = await e.discord.press(santa, e.hub, "santa:gift")
        dm_form = await e.discord.press(santa, e.dm_message(santa), DM_GIFT)
        async with e.santa.releasing:
            for form in (hub_form, dm_form):
                busy = await e.discord.submit(santa, form, "New pick", "")
                assert "being posted" in busy.text and e.store.gift_from(santa.id)["anime"] == "Frieren"

    run(monkeypatch, tmp_path, scenario)


def test_buttons_in_an_earlier_events_threads_stay_dead(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        receiver = e.recipient_of(santa)
        await e.send_gift(santa)
        await e.threads()
        (old_card,) = e.thread(receiver)
        ask = await e.ask("Reset")
        await e.discord.press(e.owner, ask, "Erase the event")
        await e.signed_up()
        await e.shuffle()
        await e.everyone_sends()
        await e.threads()
        for custom in (RATE, GUESS):
            reply = await e.discord.press(receiver, old_card, custom)
            assert reply.kind == "reply" and "out of date" in reply.text, custom
        assert e.store.person(receiver.id)["santa_guess_id"] is None
        assert e.store.gift_to(receiver.id)["rating"] is None

    run(monkeypatch, tmp_path, scenario)


def test_a_rating_form_left_open_across_a_reset_changes_nothing(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        receiver = e.recipient_of(santa)
        await e.send_gift(santa)
        await e.threads()
        form = await e.discord.press(receiver, e.thread(receiver)[0], RATE)
        ask = await e.ask("Reset")
        await e.discord.press(e.owner, ask, "Erase the event")
        await e.signed_up()
        await e.shuffle()
        await e.everyone_sends()
        await e.threads()
        reply = await e.discord.submit(receiver, form, 1)
        assert "out of date" in reply.text and e.store.gift_to(receiver.id)["rating"] is None

    run(monkeypatch, tmp_path, scenario)


def test_a_deleted_thread_is_made_again_with_what_it_showed(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        receiver = e.recipient_of(santa)
        await e.send_gift(santa)
        await e.threads()
        await e.rate(receiver, e.thread(receiver)[0], 7)
        old = e.store.person(receiver.id)["thread_id"]
        e.discord.delete_thread(old)
        done = await e.threads()
        assert "Opened 1" in done.text
        assert e.store.person(receiver.id)["thread_id"] != old
        (card,) = e.thread(receiver)
        assert "Frieren" in text_of(card) and "7/10" in text_of(card) and buttons(card)

    run(monkeypatch, tmp_path, scenario)


# ---- carrying on from the first version ------------------------------------------------------------------------------

def a_first_version_event_on_discord(e, tmp_path):
    """The rules test's half-finished first-version database, with its hub and three threads existing on Discord."""
    path = tmp_path / "santa.db"
    first_version(path)
    conn = sqlite3.connect(path)
    five = e.discord.person("Eve")
    ids = {n: p.id for n, p in enumerate(e.players + [five], start=1)}
    for old, new in ids.items():
        for column in ("user_id", "recipient_id", "santa_guess_id", "guess_id"):
            conn.execute(f"UPDATE people SET {column} = ? WHERE {column} = ?", (new, old))
        conn.execute("UPDATE gifts SET santa_id = ? WHERE santa_id = ?", (new, old))
        conn.execute("UPDATE people SET name = ? WHERE user_id = ?", ((e.players + [five])[old - 1].name, new))
    hub = e.discord._message(HUB, {"content": "old hub"})
    e.discord.messages[HUB] = {int(hub["id"]): hub}
    conn.executemany("UPDATE meta SET value = ? WHERE key = ?", [
        (hub["id"], "hub_message_id"), (str(HUB), "hub_channel_id"), (str(FORUM), "forum_id")])
    cards = {}
    for n in (2, 3, 4):
        person = (e.players + [five])[n - 1]
        tid = 710000000000000000 + n
        old_button = {"type": 2, "style": 1, "label": "Already Seen It", "custom_id": f"santa:reroll:{n}:1"}
        card = e.discord._message(tid, {"content": "old post", "components": [{"type": 1, "components": [old_button]}]},
                                  mid=tid)
        e.discord.threads[tid] = {
            "id": str(tid), "guild_id": "999000111222333444", "parent_id": str(FORUM), "owner_id": "800000000000000001",
            "type": 11, "name": f"{person.name} (Elf {n})", "message_count": 1, "member_count": 1,
            "rate_limit_per_user": 0, "flags": 0,
            "thread_metadata": {"archived": False, "locked": False, "auto_archive_duration": 10080,
                                "archive_timestamp": "2026-01-01T00:00:00+00:00"}}
        e.discord.thread_names[tid] = e.discord.threads[tid]["name"]
        e.discord.messages[tid] = {tid: card}
        conn.execute("UPDATE people SET thread_id = ? WHERE user_id = ?", (tid, person.id))
        cards[n] = card
    conn.commit()
    conn.close()
    return e.players + [five], cards


def test_the_current_event_carries_on_after_the_update(monkeypatch, tmp_path):
    async def main():
        e = Event(monkeypatch, tmp_path)
        everyone, cards = a_first_version_event_on_discord(e, tmp_path)
        await e.start()
        try:
            async def ready():
                pass

            monkeypatch.setattr(e.bot, "wait_until_ready", ready)
            await e.santa.catch_up()
            assert "Submit Gift" in text_of(e.hub) and "one anime" in text_of(e.hub), "the old hub is rewritten"

            alice, bob, carol, dave, eve = everyone
            stale = await e.discord.press(bob, cards[2], "Already Seen It")
            assert "before the update" in stale.text

            view = await e.discord.press(carol, e.hub, "santa:gift")
            assert "form" == view.kind, "the Santa whose picks were all seen sends a new one"
            await e.discord.submit(carol, view, "Pluto", "")

            done = await e.threads()
            assert "Posted 4 of 4" in done.text and "Opened 2" in done.text, done.text
            assert sorted(e.discord.thread_names.values()) == ["Alice", "Bob", "Carol", "Dave", "Eve"], "aliases gone"
            (old, new) = e.thread(bob)
            assert "B1" in text_of(new) and "A gift from Elf 1" in text_of(new)
            rated = await e.rate(bob, new, 8)
            assert rated.kind == "update"
            await e.open_hub()                                   # now with a welcome channel
            assert e.store.get("welcome_id") == str(WELCOME) and len(e.store.people()) == 5
            await e.reveal()
            assert e.store.phase() == db.REVEALED
        finally:
            await e.bot.close()

    asyncio.run(main())


def test_welcomes_use_the_announcements_channel_until_a_welcome_channel_is_chosen(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        e.store.set("welcome_id", "")
        before = len(e.discord.posts)
        await e.register(e.players[0])
        assert [c for c, _, _ in e.discord.posts[before:]] == [HUB]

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
            e.store.register(10**17 + n, f"Member {n} " + "x" * 25, f"Alias {n} " + "y" * 18, "", "likes", "", top10="ten")
        before = len(e.discord.posts)
        await e.shuffle()
        pings = e.discord.posts[before:]
        assert len(pings) > 1 and all(len(m["content"]) <= 2000 and m["content"].count("<@") <= 100 for _, m, _ in pings)
        assert sum(m["content"].count("<@") for _, m, _ in pings) == 80
        for uid in [p["user_id"] for p in e.store.people()]:
            assert e.store.submit(uid, "*" * 100, "_" * 500) is None
        status = await e.command("santa-admin")
        assert len(status.message["embeds"][0]["description"]) <= 4096
        before = len(e.discord.posts)
        assert "Posted 80 of 80" in (await e.threads()).text
        for _, m, body in e.discord.posts[before:]:
            assert len(m["content"]) <= 2000
            for em in m.get("embeds", []):
                assert len(em["description"]) <= 4096
        assert all(len(n) <= 100 for n in e.discord.thread_names.values())
        for uid in [p["user_id"] for p in e.store.people()]:
            e.store.rate(uid, 10)
        ask = await e.ask("Reveal")
        before = len(e.discord.posts)
        await e.discord.press(e.owner, ask, "Reveal everything")
        pages = [em["description"] for c, m, _ in e.discord.posts[before:] if c == HUB for em in m["embeds"]]
        assert len(pages) > 1 and all(len(p) <= 4096 for p in pages)
        assert sum(p.count("→ gifted") for p in pages) == 80, "no entry is cut off"
        assert sum(p.count("** — 10 pt") for p in pages) == 80, "everyone is on the leaderboard"

    run(monkeypatch, tmp_path, scenario)


def test_a_rating_is_kept_and_said_so_when_the_post_cannot_be_redrawn(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        santa = e.players[0]
        receiver = e.recipient_of(santa)
        await e.send_gift(santa)
        await e.threads()
        e.discord.fail_updates = True
        reply = await e.rate(receiver, e.thread(receiver)[0], 6)
        assert reply.kind == "reply" and reply.ephemeral and "Saved" in reply.text and "6/10" in reply.text
        assert CONTACT in reply.text and e.store.gift_to(receiver.id)["rating"] == 6

    run(monkeypatch, tmp_path, scenario)


def test_a_form_that_breaks_still_says_whom_to_ask(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()

        def broken(*_):
            raise RuntimeError("disk full")

        monkeypatch.setattr(e.store, "submit", broken)
        reply = await e.send_gift(e.players[0])
        assert reply.ephemeral and "may not have gone through" in reply.text and CONTACT in reply.text

    run(monkeypatch, tmp_path, scenario)


# ---- the second audit -----------------------------------------------------------------------------------------------

def test_links_hidden_in_members_words_are_never_clickable(monkeypatch, tmp_path):
    async def scenario(e):
        trap = "hi [a](https://one.example) [claim](https://evil.example)"
        await e.open_hub()
        for who in e.players:
            alias = "[a](t.co/x) [b](t.co/y)" if who is e.players[0] else None
            await e.register(who, alias, likes=trap, dislikes=trap)
        await e.shuffle()
        for who in e.players:
            await e.send_gift(who, trap, trap)
        await e.threads()
        for who in e.players:
            await e.command("santa-status", who=who)
            await e.discord.press(who, e.hub, "santa:match")
            await e.rate(who, e.thread(who)[0], 5)
            await e.guess_santa(who, e.thread(who)[0], e.someone_else(who))
        await e.reveal()
        for who in e.players:
            await e.command("santa-status", who=who)
        shown = [m for _, m, _ in e.discord.posts] + [m for sent in e.discord.dm_messages.values() for m in sent]
        shown += [m for thread in e.discord.messages.values() for m in thread.values()]
        shown += [r.message for r in e.discord.replies.values() if r.kind != "form" and r.message]
        assert any("evil.example" in everything(m) for m in shown), "the words are still there to read"
        assert not [everything(m) for m in shown if "](" in everything(m)]

    run(monkeypatch, tmp_path, scenario)


def test_the_reveal_pings_only_the_receiver_and_their_santa(monkeypatch, tmp_path):
    async def scenario(e):
        victim = e.discord.person("Victim")
        await e.open_hub()
        for who in e.players:
            await e.register(who, f"<@{victim.id}>" if who is e.players[0] else None)
        await e.shuffle()
        await e.threads()
        before = len(e.discord.posts)
        await e.reveal()
        told = {channel: body for channel, _, body in e.discord.posts[before:] if channel in e.discord.threads}
        assert len(told) == 4
        for who in e.players:
            allowed = told[e.store.person(who.id)["thread_id"]]["allowed_mentions"]
            assert allowed["parse"] == [] and set(allowed["users"]) == {who.id, e.santa_of(who).id}

    run(monkeypatch, tmp_path, scenario)


def test_a_set_time_posting_that_fails_completely_is_tried_again(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.everyone_sends()
        await e.threads("20:00")
        due = datetime.fromisoformat(e.store.get("deliver_at"))
        e.discord.forbid_channels.add(FORUM)
        e.discord.closed_dms = True                              # the owner can't be told yet either
        first = due + timedelta(seconds=30)
        await e.santa.tick(first)
        again = datetime.fromisoformat(e.store.get("deliver_at"))
        assert again == first + timedelta(minutes=10) and not e.discord.thread_names
        await e.santa.tick(again - timedelta(minutes=1))
        assert datetime.fromisoformat(e.store.get("deliver_at")) == again, "not before its time"

        e.discord.closed_dms = False
        told = lambda: [d for d in e.backups() if "set-time posting" in d[0]]       # noqa: E731
        await e.santa.tick(again)
        assert len(told()) == 1 and "try again" in told()[0][0], "told as soon as a message gets through"
        third = datetime.fromisoformat(e.store.get("deliver_at"))
        await e.santa.tick(third)
        assert len(told()) == 1, "and not again for every retry"

        e.discord.forbid_channels.clear()
        await e.santa.tick(datetime.fromisoformat(e.store.get("deliver_at")))
        assert len(e.discord.thread_names) == 4 and e.store.get("deliver_at") == ""
        assert len(told()) == 2 and "Posted 4 of 4" in told()[1][0]

    run(monkeypatch, tmp_path, scenario)


def test_a_retry_can_be_cancelled_and_a_partial_posting_is_not_repeated(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.everyone_sends()
        await e.threads("20:00")
        due = datetime.fromisoformat(e.store.get("deliver_at"))
        e.discord.forbid_channels.add(FORUM)
        await e.santa.tick(due)
        assert e.store.get("deliver_at")
        await e.threads("cancel")
        assert e.store.get("deliver_at") == ""
        e.discord.forbid_channels.clear()
        e.discord.fail_after = 2
        await e.threads("20:00")
        await e.santa.tick(datetime.fromisoformat(e.store.get("deliver_at")))
        assert len(e.discord.thread_names) == 2 and e.store.get("deliver_at") == ""

    run(monkeypatch, tmp_path, scenario)


def test_archived_old_threads_are_renamed_and_a_failure_is_reported(monkeypatch, tmp_path):
    async def main():
        e = Event(monkeypatch, tmp_path)
        a_first_version_event_on_discord(e, tmp_path)
        await e.start()
        try:
            for thread in e.discord.threads.values():
                thread["thread_metadata"]["archived"] = True
            e.discord.forbid_rename = True
            done = await e.threads()
            assert "Couldn't rename" in done.text and "alias" in done.text
            e.discord.forbid_rename = False
            for thread in e.discord.threads.values():
                thread["thread_metadata"]["archived"] = True
            done = await e.threads()
            assert "Couldn't rename" not in done.text
            assert sorted(e.discord.thread_names.values()) == ["Alice", "Bob", "Carol", "Dave", "Eve"]
        finally:
            await e.bot.close()

    asyncio.run(main())


def test_a_newly_set_time_that_fails_is_reported_again(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.everyone_sends()
        e.discord.forbid_channels.add(FORUM)
        told = lambda: [d for d in e.backups() if "set-time posting" in d[0]]       # noqa: E731
        for expected in (1, 2):                       # the owner cancels the first time and sets another
            await e.threads("20:00")
            await e.santa.tick(datetime.fromisoformat(e.store.get("deliver_at")))
            assert len(told()) == expected
            await e.threads("cancel")

    run(monkeypatch, tmp_path, scenario)
