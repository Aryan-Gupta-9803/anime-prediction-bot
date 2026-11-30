"""Regression tests for the problems found in the repo audit: restoring after host trouble, picks racing a lock,
Discord refusing a post, and a handful of smaller faults."""
import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys

import aiohttp
import discord
import pytest

import backup
import storage
from cogs.season import anime_autocomplete
from conftest import PROJECT, RESULTS, TITLES
from fakes import FakeUser, leftover_ballot

GEAR5 = discord.app_commands.Choice(name="gear 5", value="gear5")
UPDOWN = discord.app_commands.Choice(name="ups and downs", value="updown")
MINORITY = discord.app_commands.Choice(name="Minority Multiplier", value="minority-multiplier")
NOT_POSTED = "couldn't post"


def run(coro):
    return asyncio.run(coro)


def http_error(status=503):
    return discord.HTTPException(type("R", (), {"status": status, "reason": "x"})(), "server error")


async def open_week(env, week_type=None, multipliers=""):
    await env.setup_channels()
    await env.start_season(TITLES)
    await env.weeks.event_template.callback(env.weeks, env.inter(env.admin), "Standard", week_type, "", multipliers)


async def edit(env, user, **ranks):
    """/pick with only the given fields, e.g. edit(env, alice, r3="Bleach")."""
    i = env.inter(user)
    await env.user_cog.pick.callback(env.user_cog, i, *[ranks.get(f"r{n}", "") for n in range(1, 11)], None, None)
    return i


async def end_week(env, *ranks, week=""):
    i = env.inter(env.admin)
    await env.weeks.end_week.callback(env.weeks, i, week, *ranks)
    return i


# ---- 1: a fresh host never settles for empty or old data because of a network problem --------------------------------

@pytest.mark.parametrize("error", [http_error(503), aiohttp.ClientConnectionError("reset")], ids=["discord", "network"])
@pytest.mark.parametrize("where", ["history", "download"])
def test_a_failed_first_start_tries_the_restore_again_next_time(env, tmp_path, where, error):
    async def scenario():
        await env.play_week()
        await env.backups.save_if_due()
        newest = max(env.backups_channel.messages.values(), key=lambda m: m.id)
        real_history, real_read = env.backups_channel.history, newest.attachments[0].read

        async def broken_history(limit=100, **kw):
            raise error
            yield

        async def broken_read():
            raise error

        if where == "history":
            env.backups_channel.history = broken_history
        else:
            newest.attachments[0].read = broken_read
        path = str(tmp_path / "prediction.db")
        with pytest.raises(Exception):
            await backup.prepare_storage(env.client, path)

        env.backups_channel.history, newest.attachments[0].read = real_history, real_read
        assert await backup.prepare_storage(env.client, path) == "restored"
        assert len(storage.list_weeks()) == 1
    run(scenario())


def test_a_download_failure_never_falls_back_to_an_older_backup(env, tmp_path):
    async def scenario():
        await env.play_week()
        await env.weeks.event_template.callback(env.weeks, env.inter(env.admin), "Standard", None, "")
        newest = await backup.post_backup(env.client, "newer")

        async def broken_read():
            raise http_error()

        newest.attachments[0].read = broken_read
        with pytest.raises(backup.BackupError):
            await backup.prepare_storage(env.client, str(tmp_path / "prediction.db"))
    run(scenario())


def test_a_database_nothing_was_ever_written_to_still_counts_as_new(tmp_path):
    path = str(tmp_path / "prediction.db")
    assert storage.open_db(path) is True
    storage.close_db()                                      # the process was killed before startup finished
    assert storage.open_db(path) is True
    storage.seed_default_templates()
    assert storage.open_db(path) is False


@pytest.mark.parametrize("damage", [
    "UPDATE meta SET value = '0' WHERE key = 'revision'",
    "DELETE FROM meta WHERE key = 'revision'",
    "UPDATE meta SET value = 'abc' WHERE key = 'revision'",
], ids=["zeroed", "missing", "unreadable"])
def test_a_database_that_holds_data_is_never_treated_as_new(env, damage):
    storage.add_anime("Some Show")                    # treating this as new would restore a backup over it
    storage._db().execute(damage)
    storage.close_db()
    assert storage.open_db(env.db_path) is False
    assert storage.get_anime_list() == ["Some Show"]


def test_restored_data_counts_as_changed_so_it_gets_backed_up_again(env):
    storage.add_anime("Some Show")
    storage.mark_backed_up(storage.get_revision())
    data, _ = storage.snapshot()
    storage.restore_snapshot(data)
    assert storage.is_dirty()


# ---- 2: a database that is only busy is never set aside --------------------------------------------------------------

def test_a_locked_database_stops_startup_and_is_left_alone(env, monkeypatch):
    path = env.db_path
    storage.close_db()
    monkeypatch.setattr(storage, "_connect", lambda p: sqlite3.connect(p, timeout=0, check_same_thread=False, isolation_level=None))
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(sqlite3.OperationalError):
            storage.open_db(path)
        folder = os.path.dirname(path)
        assert not [f for f in os.listdir(folder) if f.startswith(os.path.basename(path) + ".corrupt")]
        assert os.path.exists(path)
    finally:
        other.rollback()
        other.close()


# ---- 3: picks, locks and edits take turns -------------------------------------------------------------------------

def hold_first_post(env):
    """Makes the first post to the picks channel wait until the returned event is set."""
    release, real, held = asyncio.Event(), env.picks.send, []

    async def send(*args, **kwargs):
        if not held:
            held.append(True)
            await release.wait()
        return await real(*args, **kwargs)

    env.picks.send = send
    return release


@pytest.mark.parametrize("closer", ["lock", "end_week"])
def test_a_pick_in_progress_finishes_before_the_week_closes(env, closer):
    async def scenario():
        await open_week(env)
        release = hold_first_post(env)
        pick = asyncio.create_task(env.pick(env.alice, RESULTS))
        await asyncio.sleep(0.05)
        if closer == "lock":
            i = env.inter(env.admin)
            close = asyncio.create_task(env.weeks.lock.callback(env.weeks, i))
        else:
            close = asyncio.create_task(end_week(env, *RESULTS))
        await asyncio.sleep(0.05)
        assert not storage.week_is_locked(storage.get_current_week()), "closing must wait for the pick"
        release.set()
        await asyncio.gather(pick, close)
        assert storage.week_is_locked(storage.get_current_week())
        if closer == "lock":
            assert "with 1 submission(s)" in i.all_text
        else:
            assert len(storage.list_scores("week-1")) == 1
        late = await env.pick(env.bob, RESULTS)
        assert "locked" in late.all_text and storage.get_prediction("week-1", str(env.bob.id)) is None
    run(scenario())


def test_ending_the_season_waits_for_a_pick_in_progress(env):
    async def scenario():
        await env.play_week()
        await env.weeks.event_template.callback(env.weeks, env.inter(env.admin), "Standard", None, "")
        release = hold_first_post(env)
        pick = asyncio.create_task(env.pick(env.alice, RESULTS))
        await asyncio.sleep(0.05)
        task, i = await env.start_command(lambda i: env.weeks.end_season.callback(env.weeks, i))
        await env.click(env.confirm_view(i), 0)
        await asyncio.sleep(0.05)
        assert not storage.season_ended()
        release.set()
        await asyncio.gather(pick, task)
        assert storage.season_ended() and storage.get_prediction("week-2", str(env.alice.id)) is not None
    run(scenario())


def test_the_real_bot_has_the_lock_the_commands_use():
    import bot                                               # the fakes carry their own, so check the real one
    assert isinstance(bot.PredictionBot().picks_lock, asyncio.Lock)


def test_two_quick_edits_both_stick_and_share_one_post(env):
    async def scenario():
        await open_week(env)
        release = hold_first_post(env)
        first = asyncio.create_task(edit(env, env.alice, r1="One Piece"))
        await asyncio.sleep(0.05)
        second = asyncio.create_task(edit(env, env.alice, r2="Bleach"))
        await asyncio.sleep(0.05)
        release.set()
        await asyncio.gather(first, second)
        saved = storage.prediction_ranks(storage.get_prediction("week-1", str(env.alice.id)))
        assert saved[:2] == ["One Piece", "Bleach"] and len(env.picks.messages) == 1
    run(scenario())


# ---- 4: Discord refusing an announcement never leaves a command half done --------------------------------------------

def test_opening_locking_and_reopening_a_week_survive_a_refused_announcement(env):
    async def scenario():
        await env.setup_channels()
        await env.start_season(TITLES)
        env.announce.forbid_send = True
        for command in (
            lambda i: env.weeks.event_template.callback(env.weeks, i, "Standard", None, ""),
            lambda i: env.weeks.lock.callback(env.weeks, i),
            lambda i: env.weeks.unlock.callback(env.weeks, i),
        ):
            i = env.inter(env.admin)
            await command(i)
            assert NOT_POSTED in i.all_text, i.all_text
        assert storage.get_current_week_id() == "week-1"
    run(scenario())


@pytest.mark.parametrize("error", [None, http_error(500)], ids=["forbidden", "server error"])
def test_results_are_backed_up_even_when_they_cannot_be_posted(env, error):
    async def scenario():
        await open_week(env)
        await env.pick(env.alice, RESULTS)
        if error is None:
            env.announce.forbid_send = True
        else:
            async def broken(*a, **k):
                raise error
            env.announce.send = broken
        before = len(env.backups_channel.messages)
        i = await end_week(env, *RESULTS)
        assert NOT_POSTED in i.all_text and len(storage.list_scores()) == 1
        assert len(env.backups_channel.messages) == before + 1

        i = env.inter(env.admin)
        await env.weeks.end_season.callback(env.weeks, i)
        assert NOT_POSTED in i.all_text and storage.season_ended()
        assert len(env.backups_channel.messages) == before + 2
    run(scenario())


def test_starting_a_season_survives_a_refused_announcement(env):
    async def scenario():
        await env.setup_channels()
        env.announce.forbid_send = True
        i = await env.start_season(TITLES)
        assert NOT_POSTED in i.all_text and len(storage.get_anime_list()) == len(TITLES)
    run(scenario())


def test_a_backup_that_fails_for_any_reason_is_reported_not_raised(env):
    async def scenario():
        async def broken(*a, **k):
            raise aiohttp.ClientConnectionError("reset")
        env.backups_channel.send = broken
        problem = await backup.try_backup(env.client, "test")
        assert problem and "reset" in problem and backup.state.last_error == problem
    run(scenario())


# ---- 5: results always fit in Discord's limits -----------------------------------------------------------------------

def test_long_titles_split_the_results_into_posts_that_fit(env):
    titles = [(f"{n} " + "long title words " * 8)[:99] + "x" for n in range(10, 34)]

    async def scenario():
        await env.setup_channels()
        await env.start_season(titles)
        await env.season.season_rule.callback(env.season, env.inter(env.admin), MINORITY)
        await env.weeks.event_template.callback(env.weeks, env.inter(env.admin), "Standard", None, "")
        await end_week(env, *titles[:10])
        await env.weeks.event_template.callback(env.weeks, env.inter(env.admin), "Standard", UPDOWN, "")
        chart = [titles[n] for n in (1, 0, 3, 2, 5, 4, 20, 21, 22, 23)]
        for n in range(15):
            await env.pick(FakeUser(f"member_with_a_long_username_{n:03d}"), [chart[(3 * n + k) % 10] for k in range(3)], 3, 3)
        env.announce.sent.clear()
        await end_week(env, *chart)
        posts = [e.description for _, e, _ in env.announce.sent]
        assert all(len(p) <= 4096 for p in posts), [len(p) for p in posts]
        everything = "\n".join(posts)
        for heading in ("Actual top 10", "Minority Multiplier", "Ups and Downs vs Week 1", "Leaderboard"):
            assert f"### {heading}" in everything
        assert env.announce.sent[0][0].startswith("Hello everyone!")
    run(scenario())


# ---- 6: a title dropped from the list is pointed out -----------------------------------------------------------------

def test_editing_one_rank_names_any_pick_that_left_the_list(env):
    async def scenario():
        await open_week(env)
        await env.pick(env.alice, RESULTS)
        await env.season.remove_anime.callback(env.season, env.inter(env.admin), "Bleach")

        guide = await edit(env, env.alice)
        assert "'Bleach' is no longer on the season list" in guide.sent[-1].embed.description

        out = await edit(env, env.alice, r1="86")
        assert "'Bleach' is no longer on the season list, so rank #3 is now empty" in out.all_text
        out = await edit(env, env.alice, r3="86")
        assert "no longer on the season list" not in out.all_text
    run(scenario())


# ---- 7: correcting a chart that a later week was scored against ------------------------------------------------------

def test_fixing_last_weeks_chart_says_to_rescore_the_ups_and_downs_week(env):
    async def scenario():
        await env.play_week()
        await env.weeks.event_template.callback(env.weeks, env.inter(env.admin), "Standard", UPDOWN, "")
        await env.pick(env.alice, RESULTS, 0, 0)
        first = await end_week(env, *RESULTS)
        assert "re-score" not in first.all_text

        same = await end_week(env, RESULTS[0], week="week-1")
        assert "re-score" not in same.all_text, "an unchanged chart needs no re-score"
        changed = await end_week(env, RESULTS[1], RESULTS[0], week="week-1")
        assert "Week 2 was scored against this chart" in changed.all_text
        assert "/end-week week:week-2" in changed.all_text
    run(scenario())


# ---- 8: /set-points says which rank bonuses it removed ---------------------------------------------------------------

def test_set_points_on_gear_5_warns_when_an_extra_rank_bonus_is_dropped(env):
    async def scenario():
        await open_week(env, GEAR5, "1:2")
        i = env.inter(env.admin)
        await env.weeks.set_points.callback(env.weeks, i, 3, 1, "", "1:2")
        assert "reset" not in i.all_text
        i = env.inter(env.admin)
        await env.weeks.set_points.callback(env.weeks, i, 3, 1, "")
        assert "rank multipliers were reset for rank 1;" in i.all_text
        assert storage.get_rules("week-1")[5] == (15, 5)
    run(scenario())


# ---- 9: a finished results form never says it timed out --------------------------------------------------------------

@pytest.mark.parametrize("finish_by", ["keep", "second form"])
def test_the_results_form_stops_its_timer_once_saved(env, finish_by):
    async def scenario():
        await open_week(env)
        i = env.inter(env.admin)
        await env.weeks.end_week.callback(env.weeks, i, "")
        for box, title in zip(i.modal.inputs, RESULTS[:5]):
            box._value = title
        first = env.inter(env.admin)
        await i.modal.on_submit(first)
        view = first.sent[-1].view
        click = env.inter(env.admin)
        if finish_by == "keep":
            await view.children[1].callback(click)
        else:
            await view.children[0].callback(click)
            for box, title in zip(click.modal.inputs, ["Not A Show"] * 5):
                box._value = title
            await click.modal.on_submit(env.inter(env.admin))
            assert not view.is_finished(), "a refused second half must leave the buttons working"
            for box, title in zip(click.modal.inputs, RESULTS[5:]):
                box._value = title
            await click.modal.on_submit(env.inter(env.admin))
        assert storage.get_results("week-1") is not None and view.is_finished()
    run(scenario())


# ---- 10: the host's launcher is saved in the repo ----------------------------------------------------------------------

def test_the_launcher_pulls_the_code_and_leaves_the_hosts_own_files_alone(tmp_path):
    # A tracked file called start.py would overwrite the host's main file, and a rollback past it would delete it.
    assert not os.path.exists(os.path.join(PROJECT, "start.py"))
    launcher = os.path.join(PROJECT, "hosting", "wispbyte_start.py")
    remote, server = tmp_path / "remote", tmp_path / "server"
    (remote / "hosting").mkdir(parents=True)
    server.mkdir()
    shutil.copy(launcher, remote / "hosting" / "wispbyte_start.py")
    (remote / "bot.py").write_text("print('bot ran with', open('.env').read(), open('data/db').read())\n")
    for command in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *command], cwd=remote, check=True)
    with open(launcher) as f:
        pasted = f.read() + "# edited on the host\n"
    (server / "start.py").write_text(pasted)
    (server / ".env").write_text("settings")
    (server / "data").mkdir()
    (server / "data" / "db").write_text("data")
    done = subprocess.run(
        [sys.executable, "start.py"], cwd=server, env={**os.environ, "REPO_URL": str(remote)},
        capture_output=True, text=True, timeout=60,
    )
    assert "Synced with GitHub." in done.stdout and "bot ran with settings data" in done.stdout, done.stdout + done.stderr
    assert (server / "start.py").read_text() == pasted


# ---- 11: only the bot's own backups are picked automatically ----------------------------------------------------------

def test_a_backup_file_someone_else_shares_is_never_picked_automatically(env, tmp_path):
    async def scenario():
        await env.play_week()
        await env.backups.save_if_due()
        storage.add_anime("Hand Edited")
        edited, _ = storage.snapshot()
        shared = env.backups_channel.plant("prediction-backup-29991231-235959.db", edited, author=env.alice)

        message, _, info = await backup.latest_valid_backup(env.client)
        assert message is not shared and info["titles"] == len(TITLES)
        assert await backup.prepare_storage(env.client, str(tmp_path / "prediction.db")) == "restored"
        assert "Hand Edited" not in storage.get_anime_list()
    run(scenario())


# ---- 13, 14, 16 -------------------------------------------------------------------------------------------------------

def test_unscored_and_already_scored_weeks_are_named_week_n(env):
    async def scenario():
        await env.play_week()
        i = env.inter(env.admin)
        await env.season.season_rule.callback(env.season, i, MINORITY)
        assert "Week 1" in i.all_text and "week-1" not in i.all_text
        await env.weeks.event_template.callback(env.weeks, env.inter(env.admin), "Standard", None, "")
        task, i = await env.start_command(lambda i: env.weeks.end_season.callback(env.weeks, i))
        assert "Week 2" in i.sent[0].text and "week-2" not in i.sent[0].text
        await env.click(env.confirm_view(i), 1)
        await task
        assert all("week-" not in (m.content or "") for m in env.backups_channel.messages.values())
    run(scenario())


def test_remove_anime_suggestions_cope_with_a_phones_curly_apostrophe(env):
    async def scenario():
        await env.setup_channels()
        await env.start_season(TITLES)
        found = await anime_autocomplete(env.inter(env.admin), "journey’s")
        assert [c.value for c in found] == ["Frieren: Beyond Journey's End"]
    run(scenario())


def test_my_score_copes_with_a_ballot_week_left_in_an_old_database(env):
    async def scenario():
        leftover_ballot("week-1")
        storage.replace_scores("week-1", [{"user_id": str(env.alice.id), "username": "alice", "points": 10,
                                           "breakdown": json.loads('[{"category": "Anime", "points": 10}]')}])
        i = env.inter(env.alice)
        await env.user_cog.my_score.callback(env.user_cog, i, "week-1")
        assert "10 pts" in i.sent[-1].embed.description
    run(scenario())
