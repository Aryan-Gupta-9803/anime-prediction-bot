"""/santa-help and /santa-status, which every member can use."""
import santa_db as db
from test_santa_flow import ALIASES, CONTACT, boxes, everything, run, text_of

TITLE = "Your Secret Santa"


async def status(e, who):
    reply = await e.command("santa-status", who=who)
    assert reply.ephemeral and TITLE in reply.text, "private, and about the person asking"
    assert CONTACT in everything(reply.message)
    return reply.text


def pair(e):
    """A member, who they gift, and who gifts them."""
    me = e.players[0]
    return me, e.recipient_of(me), e.santa_of(me)


def test_everyone_can_read_the_help_privately(monkeypatch, tmp_path):
    async def scenario(e):
        outsider = e.discord.person("Outsider")
        before = await e.command("santa-help", who=outsider)
        assert before.ephemeral and "Register" in before.text and "<#" not in before.text
        await e.open_hub()
        for who in (outsider, e.players[0], e.cohost, e.owner):
            reply = await e.command("santa-help", who=who)
            assert reply.ephemeral
            for words in ("Register", "alias", "AniList", "View My Match", "Submit Gift", "Send Gift", "one anime", "Rate",
                          "Guess My Santa", "10", "5 points", "reacting", "direct messages", "/santa-status",
                          f"<#{e.discord.hub_channel.id}>", f"<#{e.discord.forum.id}>"):
                assert words in reply.text, words
            footer = reply.message["embeds"][0]["footer"]["text"]
            assert CONTACT in footer
            assert ("/santa-admin" in footer) == (who is e.owner), "only the owner is pointed at the command center"
        assert len(reply.text) < 4096

    run(monkeypatch, tmp_path, scenario)


def test_status_before_and_during_sign_ups(monkeypatch, tmp_path):
    async def scenario(e):
        alice, bob = e.players[:2]
        assert "no Secret Santa" in await status(e, alice)
        await e.open_hub()
        nobody = await status(e, alice)
        assert "not signed up" in nobody and f"<#{e.discord.hub_channel.id}>" in nobody
        await e.register(alice, link="anilist.co/user/ali")
        await e.register(bob)
        mine = await status(e, alice)
        assert "Snow Fox" in mine and "ecilA romance" in mine and "horror" in mine and "shuffle" in mine
        assert "https://anilist.co/user/ali" in mine
        assert "Tinsel Ninja" not in mine and bob.name not in mine, "only your own"
        assert "can't DM you" not in mine
        e.discord.closed_for.add(e.players[2].id)
        await e.register(e.players[2])
        assert "can't DM you" in await status(e, e.players[2])

    run(monkeypatch, tmp_path, scenario)


def test_status_during_gifting_never_says_anything_about_your_santa(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        me, receiver, santa = pair(e)
        fresh = await status(e, me)
        assert receiver.name in fresh and "Not sent yet" in fresh and "Not open yet" in fresh
        assert santa.name not in fresh and ALIASES[santa.name] not in fresh

        await e.send_gift(santa, "Their Secret Pick")
        assert await status(e, me) == fresh, "nothing tells you whether your Santa has sent anything"

        await e.send_gift(me, "My Pick")
        sent = await status(e, me)
        assert "My Pick" in sent and "waiting to be posted" in sent and santa.name not in sent

        outsider = e.discord.person("Outsider")
        assert "didn't sign up" in await status(e, outsider)

    run(monkeypatch, tmp_path, scenario)


def test_status_once_the_threads_are_open(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        me, receiver, santa = pair(e)
        await e.threads()
        mine_thread = e.store.person(me.id)["thread_id"]
        waiting = await status(e, me)
        assert f"<#{mine_thread}>" in waiting and "Waiting for your Santa" in waiting
        assert "Guess My Santa" not in waiting, "there is no button until the gift is there"
        await e.send_gift(santa, "Their Secret Pick")
        assert await status(e, me) == waiting, "a gift that isn't posted stays a surprise"

        await e.send_gift(me, "My Pick")
        await e.threads()
        theirs = e.store.person(receiver.id)["thread_id"]
        text = await status(e, me)
        assert f"<#{theirs}>" in text and receiver.name in text and "My Pick" in text and "In their thread" in text
        assert "Their Secret Pick" in text and f"from **{ALIASES[santa.name]}**" in text
        assert "Not rated yet" in text and "No guess yet" in text and santa.name not in text

        await e.rate(receiver, e.thread(receiver)[-1], 7)
        assert "rated it 7/10" in await status(e, me)
        card = e.thread(me)[-1]
        await e.rate(me, card, 3)
        guess = e.someone_else(me, santa)
        await e.guess_santa(me, card, guess)
        text = await status(e, me)
        assert "You rated it **3/10**" in text and guess.name in text and santa.name not in text.replace(guess.name, "")

    run(monkeypatch, tmp_path, scenario)


def test_status_after_the_reveal(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        me, receiver, santa = pair(e)
        await e.send_gift(me, "My Pick")
        await e.send_gift(santa, "Their Pick")
        await e.threads()
        await e.rate(receiver, e.thread(receiver)[-1], 8)
        await e.guess_santa(me, e.thread(me)[-1], santa)
        await e.guess_santa(receiver, e.thread(receiver)[-1], e.someone_else(receiver, me))
        await e.reveal()
        text = await status(e, me)
        assert f"You gifted **{receiver.name}**" in text and "My Pick" in text and "8/10" in text
        assert f"Your Santa was **{santa.name}**" in text and ALIASES[santa.name] in text
        assert "You found them ✅" in text and "13 pts" in text
        other = await status(e, receiver)
        assert f"Your Santa was **{me.name}**" in other and "❌" in other and e.store.phase() == db.REVEALED

    run(monkeypatch, tmp_path, scenario)


def test_the_longest_possible_status_fits(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        for who in e.players:
            await e.register(who, likes="*" * 790, dislikes="_" * 800, link="anilist.co/user/" + "a_" * 80, top10="~" * 800)
        long_one = await e.command("santa-status", who=e.players[0])
        embed = long_one.message["embeds"][0]
        assert all(len(f["value"]) <= 1024 for f in embed["fields"])
        await e.shuffle()
        await e.send_gift(e.players[0], "*" * 100, "_" * 500)
        for name in ("santa-status",):
            full = (await e.command(name, who=e.players[0])).message["embeds"][0]
            assert all(len(f["value"]) <= 1024 for f in full["fields"])
        match = await e.discord.press(e.players[0], e.hub, "santa:match")
        for card in (match.message["embeds"][0], e.dm_message(e.players[0])["embeds"][0]):
            assert all(len(f["value"]) <= 1024 for f in card["fields"])
            assert len(card["description"]) + sum(len(f["name"]) + len(f["value"]) for f in card["fields"]) < 6000

    run(monkeypatch, tmp_path, scenario)


def test_someone_with_no_list_site_shows_their_top_ten_instead(monkeypatch, tmp_path):
    shows = "1. Mushishi\n2. [Nana](https://evil.example)"

    async def scenario(e):
        await e.open_hub()
        for who in e.players:
            await e.register(who, top10=shows)
        mine = (await e.command("santa-status", who=e.players[0]))
        assert "Your top 10 anime" in mine.text and "Mushishi" in mine.text and "No link given" not in mine.text
        form = await e.discord.press(e.players[0], e.hub, "santa:register")
        assert boxes(form)[2]["value"] == shows, "editing starts from what was typed"

        await e.shuffle()
        santa = e.players[0]
        view = await e.discord.press(santa, e.hub, "santa:match")
        for text in (view.text, text_of(e.dm_message(santa))):
            assert "Their top 10 anime" in text and "Mushishi" in text
            assert "Their anime list" not in text and "](" not in text, "no empty list field, no hidden links"
        taste = await e.command("santa-gift", member=str(e.recipient_of(santa).id))
        assert "Their top 10 anime" in taste.text and "Mushishi" in taste.text

    run(monkeypatch, tmp_path, scenario)


def test_the_sign_up_form_says_what_to_do_without_a_list_site(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        who = e.players[0]
        refused = await e.register(who, top10="")
        assert "top 10" in refused.text and e.store.person(who.id) is None
        await e.register(who, link="anilist.co/user/a", top10="Monster")
        status = await e.command("santa-status", who=who)
        assert "Your anime list" in status.text and "Your top 10 anime" in status.text, "both are shown if both given"

    run(monkeypatch, tmp_path, scenario)


def test_every_santa_answer_is_private(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.everyone_sends()
        await e.threads()
        me = e.players[0]
        card = e.thread(me)[0]
        await e.discord.press(e.players[1], card, "Rate")
        await e.discord.press(me, e.hub, "santa:match")
        await e.guess_santa(me, card, e.players[1])
        for name in ("santa-help", "santa-status"):
            await e.command(name, who=me)
        for name in ("santa-status", "santa-admin", "santa-help"):
            await e.command(name)
        answers = [r for r in e.discord.replies.values() if r.kind in ("reply", "thinking")]
        assert len(answers) >= 15 and all(r.ephemeral for r in answers)

    run(monkeypatch, tmp_path, scenario)
