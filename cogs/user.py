import json

import discord
from discord import app_commands
from discord.ext import commands
from discord.utils import escape_markdown as esc

import event_types
import pick_fields
import storage
from common import (
    get_text_channel,
    pick_field_options,
    given_ranks,
    post_or_edit_embed,
    rank_options,
    ranking,
    reply,
    season_totals,
    week_autocomplete,
)
import style
from style import pts, row
from textutil import clip
from validation import merge_rank_edits

REJECTED = "Submission rejected, nothing was saved (any earlier pick of yours is unchanged):"


def _jump_url(channel, message_id) -> str:
    return f"https://discord.com/channels/{channel.guild.id}/{channel.id}/{message_id}"


async def _picks_channel_or_explain(interaction: discord.Interaction):
    channel = await get_text_channel(interaction.client, "user_channel_id")
    if channel is None:
        await reply(
            interaction,
            "I can't reach the picks channel right now, so nothing was saved. A host needs to re-run `/setup`.",
        )
    return channel


async def _publish(interaction, channel, existing_message_id, embed, save):
    """Posts/edits the member's embed, then saves it; a brand-new embed is removed
    again if the save fails, so the channel never shows a pick that wasn't stored."""
    try:
        message_id = await post_or_edit_embed(channel, existing_message_id, embed)
    except discord.Forbidden:
        await reply(interaction, "I'm not allowed to post in the picks channel, so nothing was saved. Tell a host.")
        return None
    try:
        await save(message_id)
    except Exception:
        if str(message_id) != str(existing_message_id):
            try:
                await (await channel.fetch_message(message_id)).delete()
            except discord.HTTPException:
                pass
        raise
    return message_id


async def _finish_picks(
    interaction: discord.Interaction, week_id: str, canonical: list, summary: str = "", extras: dict = None,
    event=None,
):
    """Saves a validated ten-slot pick (empty slots allowed) and posts/updates the member's embed. The caller holds
    picks_lock and has checked the week is open.
    `summary` is extra text for the private reply: what the edit changed. `extras` is {key: value} for the event's
    extra pick fields; `event` is the week's EventType (needed to show them)."""
    channel = await _picks_channel_or_explain(interaction)
    if channel is None:
        return

    user_id = str(interaction.user.id)
    existing = await storage.aio.get_prediction(week_id, user_id)
    sections = [(style.week_label(week_id), [row(i, esc(t) if t else "-") for i, t in enumerate(canonical, start=1)])]
    if extras and event is not None and event.fields:
        sections.append((event.name, [row(f.label, esc(str(extras[f.key]))) for f in event.fields if f.key in extras]))
    embed = style.embed(
        f"{esc(interaction.user.display_name)}'s picks",
        *sections,
        footer="Change them any time before the lock with /pick · Last edited",
        timestamp=True,
    )

    async def save(message_id):
        await storage.aio.upsert_prediction(
            week_id, user_id, str(interaction.user), canonical, message_id, extras=pick_fields.to_stored(extras or {})
        )

    message_id = await _publish(interaction, channel, existing["message_id"] if existing else None, embed, save)
    if message_id is not None:
        empty = canonical.count("")
        note = f" ({empty} spot(s) left empty.)" if empty else ""
        await reply(
            interaction,
            f"Saved. [See your picks]({_jump_url(channel, message_id)}).{note} "
            f"You can change them until the host locks the week.{summary}",
        )


async def _prefill_ranks(week_id: str, user_id: str, valid_titles: list):
    """What to pre-fill the form with: this week's pick if there is one, otherwise the member's
    last submission from any earlier week. Titles that are no longer on the list are dropped.
    Returns (ranks, note, gone): note says where carried-over picks came from, gone is {rank: title} for the dropped."""
    existing = await storage.aio.get_prediction(week_id, user_id)
    if existing:
        ranks, note = storage.prediction_ranks(existing), ""
    else:
        last = await storage.aio.get_last_picks(user_id)
        ranks, note = (storage.prediction_ranks(last), f"copied from {style.week_label(last['week_id'])}") if last else ([""] * 10, "")
    by_norm = {storage.normalize(t): t for t in valid_titles}
    cleaned = [by_norm.get(storage.normalize(t), "") if t else "" for t in ranks]
    gone = {pos: t for pos, (t, kept) in enumerate(zip(ranks, cleaned), start=1) if t and not kept}
    return cleaned, (note if any(cleaned) else ""), gone


def _breakdown_lines(raw: str) -> list:
    try:
        rows = json.loads(raw)
    except (TypeError, ValueError):
        return []
    lines = []
    for r in rows:
        if "position" not in r:      # a row from an old awards ballot
            continue
        bonus = f" x{r['multiplier']:g}" if r.get("multiplier") else ""
        lines.append(row(r["position"], f"{esc(r['predicted']) or '-'} — {pts(r['points'])} ({r['reason']}{bonus})"))
    return lines


def _how_to_pick(week_id: str, ranks: list, note: str, event=None, extras: dict = None, gone: dict = None) -> discord.Embed:
    """What a bare /pick shows: the member's current picks and how the rank fields work."""
    label = style.week_label(week_id) + (f" ({note})" if note else "")
    shown = [row(i, esc(t) if t else "-") for i, t in enumerate(ranks, start=1)] if any(ranks) else ["You haven't picked yet."]
    how = [
        "Run `/pick` and fill in the `rank-` fields: `rank-1` is the title you think will be #1 (top of the chart), "
        "down to `rank-10`. Click a field and start typing to see matching titles.",
        "A rank you leave out keeps its current pick, so you can change just one: `/pick rank-3: Bleach`. "
        "Choose `(leave empty)` to empty a rank.",
    ]
    sections = [(f"Your picks: {label}", shown)]
    if gone:
        sections.append(("Removed titles", [
            f"'{esc(t)}' is no longer on the season list. Choose another for `rank-{pos}`." for pos, t in gone.items()
        ]))
    if event is not None and event.fields:
        have = extras or {}
        sections.append((
            f"Your {event.name} picks",
            [row(f.label, esc(str(have[f.key])) if f.key in have else "-") for f in event.fields],
        ))
        if event.pick_help:
            how.append(event.pick_help)
    return style.embed("Make your picks", *sections, ("How it works", how))


class UserCommands(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="pick", description="Submit or change your picks: fill in the rank-1 to rank-10 fields")
    @pick_field_options
    @rank_options("Your pick for rank")
    async def pick(
        self,
        interaction: discord.Interaction,
        rank_1: str = "",
        rank_2: str = "",
        rank_3: str = "",
        rank_4: str = "",
        rank_5: str = "",
        rank_6: str = "",
        rank_7: str = "",
        rank_8: str = "",
        rank_9: str = "",
        rank_10: str = "",
        # Extra fields for special events. Each needs a PickField declared in event_types.py (its description,
        # suggestions and choices come from there); tests/test_pick_fields.py checks the two lists match.
        ups: app_commands.Range[int, 0, 10] = None,
        downs: app_commands.Range[int, 0, 10] = None,
    ):
        """Fill in the rank fields to submit or change picks; ranks left out keep their current pick."""
        given_extras = pick_fields.collect(locals(), event_types.all_fields())
        given = given_ranks(rank_1, rank_2, rank_3, rank_4, rank_5, rank_6, rank_7, rank_8, rank_9, rank_10)
        await interaction.response.defer(ephemeral=True)      # first: waiting for the lock can outlast Discord's 3 seconds
        # One at a time, and closing a week waits its turn: no pick lands after a lock or overwrites another edit.
        async with interaction.client.picks_lock:
            await self._handle_pick(interaction, given, given_extras)

    async def _handle_pick(self, interaction: discord.Interaction, given: dict, given_extras: dict):
        week = await storage.aio.get_current_week()
        if week is None:
            await reply(interaction, "No event is open right now.")
            return
        if storage.week_is_locked(week):
            await reply(interaction, f"Predictions are locked for {style.week_label(week['week_id'])}.")
            return

        user_id = str(interaction.user.id)
        if week["type"] == "ballot":
            await reply(interaction, f"{style.week_label(week['week_id'])} is an awards ballot, and ballots are switched off for now.")
            return

        week_id = week["week_id"]
        event = event_types.get(week["type"])
        titles = await storage.aio.get_anime_list()
        ranks, note, gone = await _prefill_ranks(week_id, user_id, titles)
        current_extras = pick_fields.typed(event.fields, await storage.aio.get_pick_extras(week_id, user_id))

        if not given and not given_extras:
            await reply(interaction, embed=_how_to_pick(week_id, ranks, note, event, current_extras, gone))
            return

        errors, canonical, notes = merge_rank_edits(ranks, given, titles)
        if not errors and not any(canonical):
            errors.append("Every rank would be empty. Fill in at least one.")
        extra_errors, extras = pick_fields.resolve(event, given_extras, current_extras, titles)
        errors.extend(extra_errors)
        if errors:
            await reply(interaction, REJECTED + "\n" + "\n".join(f"- {e}" for e in errors))
            return

        changed = [f"#{pos} {'emptied' if not canonical[pos - 1] else esc(canonical[pos - 1])}" for pos in sorted(given)]
        changed += [f"{key} {esc(str(extras[key]))}" for key in given_extras]
        kept = sum(1 for pos in range(1, 11) if pos not in given and canonical[pos - 1])
        where = f" ({note})" if note else ""
        summary = "\nChanged: " + ", ".join(changed) + "."
        if kept:
            summary += f" Kept {kept} other rank(s) from your {'current picks' if not note else 'last picks'}{where}."
        notes += [
            f"'{esc(t)}' is no longer on the season list, so rank #{pos} is now empty."
            for pos, t in gone.items() if pos not in given
        ]
        if notes:
            summary += "\n" + "\n".join(notes)
        if extras:
            summary += f"\nYour {event.name} picks: " + ", ".join(
                f"{f.label} {esc(str(extras[f.key]))}" for f in event.fields if f.key in extras
            ) + "."
        await _finish_picks(interaction, week_id, canonical, summary, extras, event)

    @app_commands.command(name="my-score", description="See how you scored (only you can see this)")
    @app_commands.describe(week="Leave empty for the active event")
    @app_commands.autocomplete(week=week_autocomplete)
    async def my_score(self, interaction: discord.Interaction, week: str = ""):
        week_id = week or await storage.aio.get_current_week_id()
        wk = await storage.aio.get_week(week_id) if week_id else None
        if wk is None:
            await reply(interaction, "No such event, and none is active right now.")
            return

        user_id = str(interaction.user.id)
        scores = await storage.aio.list_scores()
        mine = next((s for s in scores if s["week_id"] == week_id and str(s["user_id"]) == user_id), None)
        if mine is None:
            submitted = await storage.aio.get_prediction(week_id, user_id)
            await reply(
                interaction,
                f"Your picks for {style.week_label(week_id)} are in, but it hasn't been scored yet."
                if submitted
                else f"You didn't submit picks for {style.week_label(week_id)}.",
            )
            return

        totals, _ = season_totals(scores)
        footer = None
        if user_id in totals:
            rank = next(r for r, uid, _ in ranking(totals) if uid == user_id)
            footer = f"Season total: {totals[user_id]} pts (rank {rank} of {len(totals)})"
        lines = _breakdown_lines(mine["breakdown_json"])
        embed = style.embed(
            f"Your score: {style.week_label(week_id)}",
            (pts(storage.score_points(mine)), [clip("\n".join(lines), 3500)] if lines else None),
            footer=footer,
        )
        await reply(interaction, embed=embed)

    @app_commands.command(name="leaderboard", description="Season standings, or one event's (only you can see this)")
    @app_commands.describe(week="Leave empty for the season standings")
    @app_commands.autocomplete(week=week_autocomplete)
    async def leaderboard(self, interaction: discord.Interaction, week: str = ""):
        scores = await storage.aio.list_scores(week or None)
        totals, names = season_totals(scores)
        rows = ranking(totals)
        if not rows:
            await reply(interaction, "No scores yet.")
            return

        lines = [row(rank, f"**{esc(names[uid])}** — {pts(points)}") for rank, uid, points in rows[:20]]
        mine = next(((rank, pts) for rank, uid, pts in rows if uid == str(interaction.user.id)), None)
        embed = style.embed(
            f"Leaderboard: {style.week_label(week)}" if week else "Season leaderboard",
            (None, lines),
            footer=f"You: rank {mine[0]} with {mine[1]} pts" if mine else "You have no points yet",
        )
        await reply(interaction, embed=embed)

    @app_commands.command(name="anime-list", description="The titles you can pick from this season")
    async def anime_list(self, interaction: discord.Interaction):
        titles = await storage.aio.get_anime_list()
        if not titles:
            await reply(interaction, "No season has been started yet.")
            return
        pages = style.paged(
            "Eligible anime",
            [row(i, esc(t)) for i, t in enumerate(titles, start=1)],
            subheading=f"{len(titles)} titles to choose from",
        )
        for page in pages:
            await reply(interaction, embed=page)


async def setup(bot: commands.Bot):
    await bot.add_cog(UserCommands(bot))
