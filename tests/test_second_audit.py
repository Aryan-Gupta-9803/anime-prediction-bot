"""Faults found in the second audit (the Secret Santa ones are in the test_santa_* files)."""
import asyncio
from pathlib import Path

import discord
import pytest

import storage
from conftest import RESULTS, TITLES
from test_audit_fixes import hold_first_post
import textutil

ROOT = Path(__file__).resolve().parent.parent


def run(coro):
    return asyncio.run(coro)


# ---- links hidden behind other words -----------------------------------------------------------------------------------

@pytest.mark.parametrize("typed", [
    "[claim your gift](https://evil.example)",
    "see [a](https://one.example) and [claim your gift](https://evil.example)",
    "[](https://x.example) [AniList](<https://evil.example>)",
    r"a\](https://evil.example) [b](https://evil.example)",
    "**bold** [a](b) > [c](d)",
])
def test_no_hidden_link_survives(typed):
    assert "](" not in textutil.esc(typed)


def test_ordinary_text_is_escaped_as_before():
    assert textutil.esc("snow_fox *hi*") == r"snow\_fox \*hi\*"
    assert textutil.esc("86 (2021)") == "86 (2021)" and textutil.esc(7) == "7"


def test_every_screen_uses_that_one_cleaner():
    users = [p.name for p in [*ROOT.glob("*.py"), *ROOT.glob("cogs/*.py")] if "escape_markdown" in p.read_text()]
    assert users == ["textutil.py"]


# ---- starting while Discord refuses the server -------------------------------------------------------------------------

def refusal(status):
    return discord.HTTPException(type("R", (), {"status": status, "reason": "refused"})(), "refused")


def starts(monkeypatch, outcomes):
    """Runs main() with a bot that ends each start as listed. Returns (the bot module, bots made, waits)."""
    import bot
    made, waits = [], []

    class Starts:
        def __init__(self):
            made.append(self)

        def run(self, token, **_):
            if (outcome := outcomes.pop(0)) is not None:
                raise outcome

    monkeypatch.setattr(bot, "PredictionBot", Starts)
    monkeypatch.setattr(bot.time, "sleep", waits.append)
    return bot, made, waits


def test_a_blocked_start_waits_and_tries_again_with_a_fresh_bot(monkeypatch):
    bot, made, waits = starts(monkeypatch, [refusal(429), refusal(429), None])
    bot.main()
    assert len(made) == 3 and waits == [600, 600]


@pytest.mark.parametrize("problem", [refusal(403), refusal(500), RuntimeError("bad token")])
def test_any_other_failure_still_stops_the_bot(monkeypatch, problem):
    bot, made, waits = starts(monkeypatch, [problem])
    with pytest.raises(type(problem)):
        bot.main()
    assert len(made) == 1 and not waits


# ---- replacing the season while a pick is saving -----------------------------------------------------------------------

@pytest.mark.parametrize("command", ["reset", "restore"])
def test_a_pick_in_progress_finishes_before_the_season_is_replaced(env, command):
    async def scenario():
        await env.play_week()
        await env.weeks.event_template.callback(env.weeks, env.inter(env.admin), "Standard", None, "")
        release = hold_first_post(env)
        pick = asyncio.create_task(env.pick(env.alice, RESULTS))
        await asyncio.sleep(0.05)
        if command == "reset":
            task, i = await env.start_command(lambda i: env.season.reset.callback(env.season, i))
        else:
            task, i = await env.start_command(lambda i: env.backups.restore.callback(env.backups, i, None))
        await env.click(env.confirm_view(i), 0)
        await asyncio.sleep(0.1)
        assert not task.done() and storage.get_week("week-2") is not None, "it waits for the pick"
        release.set()
        reply, _ = await asyncio.gather(pick, task)
        assert "Saved" in reply.all_text
        assert storage.list_predictions("week-2") == [], "nothing is left over for the next week-2"
        safety = [m for m in env.backups_channel.messages.values() if f"before {command}" in (m.content or "")]
        assert storage.inspect_snapshot(await safety[-1].attachments[0].read())["submissions"] == 3, "the pick is saved"
        await asyncio.wait_for(env.weeks.lock.callback(env.weeks, env.inter(env.admin)), 5)      # the lock is free again

    run(scenario())


# ---- a finished season stays finished ----------------------------------------------------------------------------------

def test_unlock_cannot_reopen_a_season_that_has_ended(env):
    async def scenario():
        await env.play_week()
        await env.weeks.end_season.callback(env.weeks, env.inter(env.admin))
        posts = len(env.announce.sent)
        i = env.inter(env.admin)
        await env.weeks.unlock.callback(env.weeks, i)
        assert "season has ended" in i.all_text and "/restore" in i.all_text and len(env.announce.sent) == posts
        assert storage.week_is_locked(storage.get_current_week())
        late = await env.pick(env.alice, TITLES[:10])
        assert "locked" in late.all_text

    run(scenario())


# ---- long lists --------------------------------------------------------------------------------------------------------

def test_every_saved_template_is_listed(env):
    async def scenario():
        for n in range(30):
            storage.save_template(f"Template {n:02d}", 2, 1, "A fairly long description " * 4)
        i = env.inter(env.admin)
        await env.weeks.list_templates_cmd.callback(env.weeks, i)
        assert all(f"Template {n:02d}" in i.all_text for n in range(30))
        assert len(i.sent) > 1 and all(len(s.content) <= 2000 and s.ephemeral for s in i.sent)

    run(scenario())
