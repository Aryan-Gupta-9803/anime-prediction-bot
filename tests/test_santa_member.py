"""/santa-help and /santa-status, which every member can use."""
import santa_db as db
from test_santa_flow import ACCEPT, CODENAMES, SEEN, run

TITLE = "Your Secret Santa"


async def status(e, who):
    reply = await e.command("santa-status", who=who)
    assert reply.ephemeral and TITLE in reply.text, "private, and about the person asking"
    return reply.text


def pair(e):
    """A member, who they gift, and who gifts them."""
    me = e.players[0]
    recipient = e.recipient_of(me)
    santa = next(p for p in e.players if e.recipient_of(p) is me)
    return me, recipient, santa


async def send_right_guesses(e, who, picks="Frieren\nBleach\nMonster"):
    await e.send_gift(who, picks, guess=e.recipient_of(who))


def test_everyone_can_read_the_help_privately(monkeypatch, tmp_path):
    async def scenario(e):
        outsider = e.discord.person("Outsider")
        before = await e.command("santa-help", who=outsider)
        assert before.ephemeral and "Register" in before.text and "<#" not in before.text
        await e.open_hub()
        for who in (outsider, e.players[0], e.cohost, e.owner):
            reply = await e.command("santa-help", who=who)
            assert reply.ephemeral
            for words in ("Register", "View My Match", "Submit Gift", "three to five", "Accept", "Already Seen It",
                          "Guess My Santa", "reacting", "direct messages", "/santa-status",
                          f"<#{e.discord.hub_channel.id}>", f"<#{e.discord.forum.id}>"):
                assert words in reply.text, words
            footer = reply.message["embeds"][0].get("footer", {}).get("text", "")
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
        await e.register(alice)
        await e.register(bob)
        mine = await status(e, alice)
        assert "Snow Fox" in mine and "ecilA romance" in mine and "horror" in mine and "shuffle" in mine
        assert "Tinsel Ninja" not in mine and bob.name not in mine, "only your own"
        assert "can't DM you" not in mine
        e.discord.closed_for.add(e.players[2].id)
        await e.register(e.players[2])
        assert "can't DM you" in await status(e, e.players[2])

    run(monkeypatch, tmp_path, scenario)


def test_status_during_gifting_never_says_anything_about_your_santa(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        me, recipient, santa = pair(e)
        fresh = await status(e, me)
        assert CODENAMES[recipient.name] in fresh and recipient.name not in fresh and "Not sent yet" in fresh
        assert "Not open yet" in fresh and santa.name not in fresh

        await send_right_guesses(e, santa)
        assert await status(e, me) == fresh, "nothing tells you whether your Santa has sent picks"

        await send_right_guesses(e, me)
        sent = await status(e, me)
        assert "Waiting to be posted" in sent and "Frieren" in sent and recipient.name in sent, "your own guess"
        assert "locks when the threads open" in sent and santa.name not in sent

        outsider = e.discord.person("Outsider")
        assert "didn't sign up" in await status(e, outsider)

    run(monkeypatch, tmp_path, scenario)


def test_status_once_the_threads_are_open(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        me, recipient, santa = pair(e)
        await send_right_guesses(e, me)
        await send_right_guesses(e, santa, "Mushishi\nNana\nPluto")
        await e.threads()
        mine_thread = e.store.person(me.id)["thread_id"]
        theirs = e.store.person(recipient.id)["thread_id"]

        text = await status(e, me)
        assert f"<#{theirs}>" in text and recipient.name in text and "(locked)" in text and "In their thread" in text
        assert f"<#{mine_thread}>" in text and "Choice 1 of 3: **Mushishi**" in text and "Nana" not in text
        assert "No guess yet" in text and santa.name not in text

        (card,) = e.thread(me)
        await e.discord.press(me, card, SEEN)
        assert "Choice 2 of 3: **Nana**" in await status(e, me)
        await e.discord.press(me, card, ACCEPT)
        guess = e.someone_else(me, santa)
        await e.guess_santa(me, card, guess)
        text = await status(e, me)
        assert "Watching **Nana**" in text and guess.name in text

    run(monkeypatch, tmp_path, scenario)


def test_status_does_not_change_when_replacement_picks_are_sent(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        me, _, santa = pair(e)
        await send_right_guesses(e, santa)
        await e.threads()
        (card,) = e.thread(me)
        for _ in range(3):
            await e.discord.press(me, card, SEEN)
        before = await status(e, me)
        assert "Waiting for new picks" in before
        await e.send_gift(santa, "Mushishi\nNana\nPluto")
        assert await status(e, me) == before

    run(monkeypatch, tmp_path, scenario)


def test_status_after_the_reveal(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        me, recipient, santa = pair(e)
        await send_right_guesses(e, me)
        await send_right_guesses(e, santa)
        await e.threads()
        await e.guess_santa(me, e.thread(me)[0], e.someone_else(me, santa))
        ask = await e.ask("Reveal")
        await e.discord.press(e.owner, ask, "Reveal everything")
        text = await status(e, me)
        assert f"You gifted **{recipient.name}**" in text and f"Your Santa was **{santa.name}**" in text
        assert "You guessed them right ✅" in text and "❌" in text
        quiet = await status(e, recipient)
        assert f"Your Santa was **{me.name}**" in quiet and e.store.phase() == db.REVEALED

    run(monkeypatch, tmp_path, scenario)


def test_the_longest_possible_status_fits(monkeypatch, tmp_path):
    async def scenario(e):
        await e.open_hub()
        for who in e.players:
            await e.register(who, likes="*" * 790, dislikes="_" * 800)
        long_one = await e.command("santa-status", who=e.players[0])
        embed = long_one.message["embeds"][0]
        assert all(len(f["value"]) <= 1024 for f in embed["fields"])
        await e.shuffle()
        await e.send_gift(e.players[0], "\n".join("*" * 99 + c for c in "abcde"), note="_" * 500)
        full = (await e.command("santa-status", who=e.players[0])).message["embeds"][0]
        assert all(len(f["value"]) <= 1024 for f in full["fields"]) and "Your guess" in str(full)

    run(monkeypatch, tmp_path, scenario)


def test_every_santa_answer_is_private(monkeypatch, tmp_path):
    async def scenario(e):
        await e.matched()
        await e.everyone_sends()
        await e.threads()
        me = e.players[0]
        card = e.thread(me)[0]
        await e.discord.press(e.players[1], card, ACCEPT)
        await e.discord.press(me, e.hub, "santa:match")
        await e.guess_santa(me, card, e.players[1])
        for name in ("santa-help", "santa-status"):
            await e.command(name, who=me)
        for name in ("santa-status", "santa-admin", "santa-help"):
            await e.command(name)
        answers = [r for r in e.discord.replies.values() if r.kind in ("reply", "thinking")]
        assert len(answers) >= 15 and all(r.ephemeral for r in answers)

    run(monkeypatch, tmp_path, scenario)
