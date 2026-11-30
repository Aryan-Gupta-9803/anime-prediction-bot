"""The look of every embed the bot posts, copied from the server's own announcement style:
a gold accent bar, a large heading, a bold subheading, and `label :: value` rows.
"""
import discord

from textutil import chunk_lines, num

ACCENT = discord.Colour(0xE7CA4D)   # the gold bar on the server's existing embeds
DESCRIPTION_LIMIT = 4096            # Discord's cap on one embed's text
PAGE_LIMIT = 3500                   # room left for the heading inside that cap


def row(label, value) -> str:
    return f"{label} :: {value}"


def week_label(week_id: str) -> str:
    """'week-3' -> 'Week 3' for announcements; any other id is shown as it is."""
    kind, _, number = str(week_id).partition("-")
    return f"Week {number}" if kind == "week" and number.isdigit() else str(week_id)


def pts(n) -> str:
    """'1 pt', '2 pts', '-1 pt', '1.5 pts'."""
    n = num(n)
    return f"{n} pt" if n in (1, -1) else f"{n} pts"


def embed(title: str, *sections, footer: "str | None" = None, timestamp: bool = False) -> discord.Embed:
    """sections are (subheading, lines) pairs; either half may be None. timestamp=True stamps the embed with
    the current time (Discord shows it, in each reader's own timezone, next to the footer).

    # Title
    ### Subheading
    label :: value
    """
    parts = [f"# {title}"]
    for subheading, lines in sections:
        if subheading:
            parts.append(f"### {subheading}")
        if lines:
            parts.append("\n".join(lines))
    result = discord.Embed(description="\n".join(parts), colour=ACCENT)
    if footer:
        result.set_footer(text=footer)
    if timestamp:
        result.timestamp = discord.utils.utcnow()
    return result


def paged(title: str, lines: list, *, subheading: "str | None" = None, footer: "str | None" = None) -> list:
    """A long list as one or more embeds that each fit Discord's limits. Every page repeats the
    heading with (n/total); the footer goes on the last page."""
    pages = chunk_lines(lines, PAGE_LIMIT) or [""]
    embeds = []
    for i, page in enumerate(pages, start=1):
        heading = title if len(pages) == 1 else f"{title} ({i}/{len(pages)})"
        embeds.append(
            embed(
                heading,
                (subheading if i == 1 else None, [page] if page else None),
                footer=footer if i == len(pages) else None,
            )
        )
    return embeds
