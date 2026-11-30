"""What members see of Secret Santa: the hub, the forms and the buttons in the watch threads.

The hub and thread buttons have fixed ids, so they keep working after the bot restarts. Greying out a button is only
cosmetic, and thread buttons are visible to everyone: every handler checks again who may do what.
"""
import logging
import re
from datetime import datetime

import discord
from discord.utils import escape_markdown as esc

import santa_db as db
import style
from common import SafeModal, reply
from textutil import clip

log = logging.getLogger("predictionbot")

NUMBERED = re.compile(r"^\s*[1-5][.)]\s+")          # "1. Frieren" -> "Frieren", but "3-gatsu no Lion" stays whole
LURK_WARNING = "Reading is invisible, but commenting, reacting or following the thread shows your name."
OUT_OF_DATE = "That button is out of date. Use the newest post in this thread."
EVENT_OVER = "The event is over."
NOT_YOURS = "Only the person this thread is for can use that button."


def santa(interaction: discord.Interaction):
    """The running Secret Santa cog (cogs/santa.py)."""
    return interaction.client.get_cog("Santa")


def embed(title: str, text: str) -> discord.Embed:
    return style.embed(title, (None, [text]))


def stamp(moment: datetime) -> str:
    """A time Discord shows in each reader's own timezone."""
    seconds = int(moment.timestamp())
    return f"<t:{seconds}:f> (<t:{seconds}:R>)"


def when_posted(store) -> str:
    due = store.get("deliver_at")
    if due:
        return f"Next posting in the forum: {stamp(datetime.fromisoformat(due))}"
    return "You'll see it in the forum once the host posts it."


# ---- the hub ----------------------------------------------------------------------------------------------------------

OPEN_BUTTONS = {db.SIGNUP: {"santa:register"}, db.GIFTING: {"santa:match", "santa:gift"}, db.REVEALED: set()}


def hub_embed(store) -> discord.Embed:
    phase = store.phase()
    if phase == db.SIGNUP:
        text = (
            "**Sign-ups are open!** Press **Register**, choose a secret codename and tell your Santa what you like "
            "and dislike. Only your Santa will see your codename.\n\nMatches come after sign-ups close."
        )
    elif phase == db.GIFTING:
        due = store.get("deliver_at")
        if store.opened():
            threads = f"**The watch threads are live** in <#{store.get('forum_id')}>."
        else:
            threads = "The watch threads open for everyone together."
        if due:
            threads += f" Next posting: {stamp(datetime.fromisoformat(due))}"
        text = (
            "🔍 **View My Match**: who you're gifting (their codename and wishlist)\n"
            "🎁 **Submit Gift**: three to five anime, best first, and your guess at who the codename is\n\n" + threads
        )
    else:
        text = "The exchange is over and everyone has been revealed. Thanks for playing!"
    return embed("🎅 Secret Santa Hub", text)


class HubView(discord.ui.View):
    def __init__(self, phase: str = None):
        super().__init__(timeout=None)
        if phase:
            for item in self.children:
                item.disabled = item.custom_id not in OPEN_BUTTONS[phase]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if str(interaction.message.id) == santa(interaction).store.get("hub_message_id"):
            return True
        await reply(interaction, "This hub is no longer in use. Look for the newer one.")
        return False

    async def on_error(self, interaction, error, item):
        log.error("Secret Santa button failed", exc_info=error)
        await reply(interaction, "Something went wrong. Try once more; if it keeps happening, tell a host.")

    @discord.ui.button(label="Register", emoji="📝", style=discord.ButtonStyle.success, custom_id="santa:register")
    async def register(self, interaction: discord.Interaction, button):
        cog = santa(interaction)
        if cog.store.phase() != db.SIGNUP:
            await reply(interaction, "Sign-ups are closed: matches are already out.")
            return
        person = cog.store.person(interaction.user.id)
        draft = cog.drafts.get((interaction.user.id, "register"))
        values = draft or ((person["codename"], person["likes"], person["dislikes"]) if person else ("", "", ""))
        await interaction.response.send_modal(RegisterForm(*values))

    @discord.ui.button(label="View My Match", emoji="🔍", style=discord.ButtonStyle.primary, custom_id="santa:match")
    async def view_match(self, interaction: discord.Interaction, button):
        store = santa(interaction).store
        if store.phase() == db.SIGNUP:
            await reply(interaction, "Matches aren't out yet.")
            return
        match = store.match(interaction.user.id)
        if match is None:
            await reply(interaction, "You're not part of this exchange.")
            return
        card = match_card(match)
        card.add_field(name="Your gift", value=clip(_santa_line(store, interaction.user.id), 1024), inline=False)
        if match["thread_id"]:            # their thread already shows who they are
            card.add_field(name="Their thread", inline=False,
                           value=f"That's **{esc(match['name'])}**: <#{match['thread_id']}>\n{LURK_WARNING}")
        await reply(interaction, embed=card)

    @discord.ui.button(label="Submit Gift", emoji="🎁", style=discord.ButtonStyle.primary, custom_id="santa:gift")
    async def submit_gift(self, interaction: discord.Interaction, button):
        cog = santa(interaction)
        problem = cog.store.submit_problem(interaction.user.id)
        if problem:
            await reply(interaction, problem)
            return
        gift = cog.store.gift_from(interaction.user.id)
        values = cog.drafts.get((interaction.user.id, "gift"))
        if values is None:
            waiting = gift is not None and gift["state"] == "queued"
            values = ("\n".join(db.picks_of(gift)) if waiting else "", gift["note"] if waiting else "",
                      cog.store.person(interaction.user.id)["guess_id"])
        await interaction.response.send_modal(GiftForm(*values, ask_guess=not cog.store.opened()))


def match_card(match) -> discord.Embed:
    """Who a Santa is gifting, as far as they may know before the threads open: the codename and wishlist."""
    card = embed(f"You're gifting: {esc(match['codename'])}", "Keep it to yourself!")
    card.add_field(name="Likes", value=clip(esc(match["likes"]), 1024), inline=False)
    card.add_field(name="Dislikes", value=clip(esc(match["dislikes"]), 1024) or "-", inline=False)
    return card


def _santa_line(store, santa_id: int) -> str:
    gift = store.gift_from(santa_id)
    if gift is None:
        return "Not sent yet. Press **Submit Gift**."
    guess = store.person(store.person(santa_id)["guess_id"])
    lock = "locked" if store.opened() else "locks when the threads open"
    lines = [f"Your guess: **{esc(guess['name'])}** ({lock})"] if guess else []
    picks = ", ".join(esc(p) for p in db.picks_of(gift))
    if gift["state"] == "queued":
        lines.append(f"Waiting to be posted. {when_posted(store)}")
    elif gift["state"] == "exhausted":
        lines.append("**They've seen all of them.** Press **Submit Gift** to send new ones.")
    else:
        lines.append("In their thread.")
    return "\n".join(lines + [picks])


# ---- /santa-help and /santa-status -----------------------------------------------------------------------------------

def help_card(store, owner: bool) -> discord.Embed:
    card = style.embed(
        "🎅 Secret Santa help",
        ("How it works", [
            "1. **Register** on the hub: choose a secret codename and say which anime you like and dislike. Only your "
            "Santa sees your codename.",
            "2. After the shuffle, **View My Match** shows who you're gifting, by codename. **Submit Gift**: three to "
            "five anime, one per line, best first, a note if you like, and your guess at who the codename is.",
            "3. When the watch threads open, you get your own in the forum. **Accept** the pick, or **Already Seen It** "
            "for the next one, and share how the watching goes. Use **Guess My Santa** there.",
            "4. At the reveal every Santa is named and the guesses are checked.",
        ]),
        ("Good to know", [
            "- Your guess about the codename locks when the threads open. Your Santa guess can change until the reveal.",
            f"- Santas, stay hidden: {LURK_WARNING[0].lower()}{LURK_WARNING[1:]}",
            "- Allow direct messages from server members: that's where your match and updates arrive.",
        ]),
        ("Commands (only you see the answers)", [
            "`/santa-status` your own sign-up, match, picks and thread",
            "`/santa-help` this guide",
        ]),
    )
    if store.get("hub_channel_id"):
        card.add_field(name="Where", inline=False,
                       value=f"Hub: <#{store.get('hub_channel_id')}> · Watch threads: <#{store.get('forum_id')}>")
    if owner:
        card.set_footer(text="You run this event: /santa-admin manages it.")
    return card


def status_card(store, user_id: int) -> discord.Embed:
    """One member's own progress. Until the reveal, nothing here says who their Santa is or whether that Santa has sent
    anything that isn't already in a thread."""
    title, hub, phase = "🎅 Your Secret Santa", store.get("hub_channel_id"), store.phase()
    if not hub:
        return embed(title, "There's no Secret Santa running right now.")
    me = store.person(user_id)
    if me is None:
        if phase == db.SIGNUP:
            return embed(title, f"You're not signed up yet. Press **Register** on the hub in <#{hub}>.")
        return embed(title, "You didn't sign up for this one.")
    card = embed(title, f"Your codename: **{esc(me['codename'])}**")

    def add(name: str, value: str):
        card.add_field(name=name, value=clip(value, 1024), inline=False)

    if me["dm_ok"] == 0 and phase != db.REVEALED:
        add("Direct messages", "⚠️ I can't DM you. Allow direct messages from server members (server name → Privacy "
                               "Settings) so your match and updates reach you.")
    if phase == db.SIGNUP:
        add("You like", esc(me["likes"]))
        add("You dislike", esc(me["dislikes"]) or "-")
        add("Next", f"Waiting for the shuffle. Until then, **Register** on the hub in <#{hub}> changes your sign-up.")
    elif phase == db.GIFTING:
        match = store.match(user_id)
        gifting = f"**{esc(match['codename'])}**"
        if match["thread_id"]:
            gifting += f", that's **{esc(match['name'])}**: <#{match['thread_id']}>"
        add("You're gifting", f"{gifting}\n{_santa_line(store, user_id)}")
        add("Your thread", _thread_line(store, me))
    else:
        rows = store.reveal_rows()
        gave = next(r for r in rows if r["santa_id"] == user_id)
        got = next(r for r in rows if r["recipient_id"] == user_id)
        text = f"You gifted **{esc(gave['recipient'])}** ({esc(gave['codename'])})."
        if gave["guess_name"] is not None:
            text += ("\nYou guessed them right ✅" if gave["guess_id"] == gave["recipient_id"]
                     else f"\nYou guessed {esc(gave['guess_name'])} ❌")
        add("As a Santa", text)
        text = f"Your Santa was **{esc(got['santa'])}**."
        if got["santa_guess_name"] is not None:
            text += ("\nYou found them ✅" if got["santa_guess_id"] == got["santa_id"]
                     else f"\nYou guessed {esc(got['santa_guess_name'])} ❌")
        add("As a receiver", text)
    return card


def _thread_line(store, me) -> str:
    if not me["thread_id"]:
        due = store.get("deliver_at")
        return "Not open yet." + (f" {when_posted(store)}" if due else "")
    gift = store.gift_to(me["user_id"])
    if gift is None or gift["state"] == "exhausted":          # the same words either way: new picks stay a surprise
        state = "Waiting for new picks from your Santa."
    else:
        picks, current = db.picks_of(gift), gift["current"]
        title = esc(picks[current - 1])
        state = (f"Watching **{title}**." if gift["state"] == "accepted"
                 else f"Choice {current} of {len(picks)}: **{title}**. Press **Accept** or **Already Seen It** there.")
    guess = store.person(me["santa_guess_id"])
    guessed = f"Your Santa guess: **{esc(guess['name'])}**" if guess else "No guess yet: **Guess My Santa** is there."
    return f"<#{me['thread_id']}>\n{state}\n{guessed}"


# ---- forms -------------------------------------------------------------------------------------------------------------

def _box(form, label: str, component, description: str = None):
    form.add_item(discord.ui.Label(text=label, description=description, component=component))
    return component


def _text(value: str, paragraph: bool = False, **options) -> discord.ui.TextInput:
    style_ = discord.TextStyle.paragraph if paragraph else discord.TextStyle.short
    return discord.ui.TextInput(style=style_, default=value or None, **options)


def _member_picker(chosen: "int | None") -> discord.ui.UserSelect:
    defaults = [discord.Object(chosen, type=discord.User)] if chosen else []
    return discord.ui.UserSelect(required=True, default_values=defaults, placeholder="Pick a member")


async def _refuse(interaction, kind: str, typed: tuple, problem: str):
    """Turns a form down but keeps what was typed for the next try."""
    santa(interaction).drafts[(interaction.user.id, kind)] = typed
    await reply(interaction, f"{problem} Press the button again; what you typed is still there.")


class RegisterForm(SafeModal, title="Secret Santa sign-up"):
    def __init__(self, codename: str, likes: str, dislikes: str):
        super().__init__()
        self.codename = _box(self, "Secret codename (not your username!)", _text(codename, min_length=2, max_length=32))
        self.likes = _box(self, "Anime you like (genres, favourites)", _text(likes, True, max_length=800))
        self.dislikes = _box(self, "Anime you dislike or want to avoid", _text(dislikes, True, max_length=800, required=False))

    async def on_submit(self, interaction: discord.Interaction):
        cog, user = santa(interaction), interaction.user
        typed = (self.codename.value, self.likes.value, self.dislikes.value)
        problem, new = cog.store.register(user.id, user.display_name, *typed, username=user.name)
        if problem:
            await _refuse(interaction, "register", typed, problem)
            return
        cog.drafts.pop((user.id, "register"), None)
        await interaction.response.defer(ephemeral=True, thinking=True)          # the DM can take a moment
        person = cog.store.person(user.id)
        codename = esc(person["codename"])
        reached = person["dm_ok"] == 1 or await cog.dm(
            user.id, f"🎅 You're in the Secret Santa as **{codename}**. I'll message you here with your match and updates."
        )
        text = f"You're in as **{codename}**. Press **Register** again to change anything before the shuffle."
        if not reached:
            text += ("\n⚠️ **I couldn't DM you.** Allow direct messages from server members (server name → Privacy "
                     "Settings), then press **Register** and submit again.")
        await reply(interaction, text)
        if new:
            await cog.post(content=f"🎅 **{user.mention}** just hopped on the sleigh with a brand-new alias!",
                           allowed_mentions=discord.AllowedMentions.none())


class GiftForm(SafeModal, title="Wrap your gift"):
    def __init__(self, picks: str, note: str, guess_id: "int | None", ask_guess: bool):
        super().__init__()
        self.picks = _box(self, "3 to 5 anime, one per line, best first",
                          _text(picks, True, max_length=600, placeholder="Frieren\nMushishi\nOdd Taxi"))
        self.note = _box(self, "A note for them (optional, stay secret!)", _text(note, True, max_length=500, required=False))
        self.guess = None
        if ask_guess:
            self.guess = _box(self, "Who is this codename? Your guess", _member_picker(guess_id),
                              "Locks when the watch threads open")

    async def on_submit(self, interaction: discord.Interaction):
        cog, user_id = santa(interaction), interaction.user.id
        guess = self.guess.values[0].id if self.guess and self.guess.values else None
        if cog.releasing.locked():
            problem = "The threads are being posted right now. Try again in a minute."
        else:
            picks = [NUMBERED.sub("", line) for line in self.picks.value.splitlines()]
            problem = cog.store.submit(user_id, picks, self.note.value, guess)
        if problem:
            await _refuse(interaction, "gift", (self.picks.value, self.note.value, guess), problem)
            return
        cog.drafts.pop((user_id, "gift"), None)
        text = f"Wrapped! {when_posted(cog.store)}\nYou can change it until it's posted."
        if cog.store.opened() and cog.store.person(user_id)["guess_id"] is None:
            text += "\nThe threads are already open, so there's no guess for you this time."
        await reply(interaction, text)


class SantaGuessForm(SafeModal, title="Who is your Santa?"):
    def __init__(self, chosen: "int | None"):
        super().__init__()
        self.guess = _box(self, "Your guess", _member_picker(chosen), "You can change it until the reveal")

    async def on_submit(self, interaction: discord.Interaction):
        store = santa(interaction).store
        guess = self.guess.values[0].id if self.guess.values else None
        problem = store.guess_santa(interaction.user.id, guess)
        if problem:
            await reply(interaction, problem)
            return
        await reply(interaction, f"Noted: you think **{esc(store.person(guess)['name'])}** is your Santa. "
                                 "You can change it until the reveal.")


# ---- the watch threads ------------------------------------------------------------------------------------------------

def opening_text(recipient_id: int) -> str:
    return (f"<@{recipient_id}>, your Secret Santa picked anime for you! Share your watching experience here.\n"
            f"-# Santas: {LURK_WARNING[0].lower()}{LURK_WARNING[1:]}")


def new_picks_text(recipient_id: int) -> str:
    return f"<@{recipient_id}>, your Santa sent new picks!"


def gift_card(gift, recipient_id: int):
    """(embed, buttons) for one posted gift. Only the picks reached so far are shown."""
    picks = [esc(p) for p in db.picks_of(gift)]
    current, state = gift["current"], gift["state"]
    view = discord.ui.View(timeout=None)
    if state == "exhausted":
        title = "🎄 All seen"
        lines = [f"You've seen all of these: {', '.join(picks)}.", "Your Santa can send new ones."]
    else:
        title = "🎄 Your gift"
        if state == "accepted":
            lines = [f"Watching **{picks[current - 1]}**. Tell us how it goes!"]
        else:
            lines = [f"Choice {current} of {len(picks)}: **{picks[current - 1]}**"]
            view.add_item(AcceptButton(gift["id"], current))
            view.add_item(RerollButton(gift["id"], current))
        if current > 1:
            lines.append(f"Already seen: {', '.join(picks[:current - 1])}")
    if gift["note"]:
        lines.append(f"\n💌 {esc(gift['note'])}")
    view.add_item(GuessButton(recipient_id))
    return embed(title, "\n".join(lines)), view


async def _answer(interaction: discord.Interaction, gift_id: int, apply):
    """The recipient's Accept or Reroll. The post is public, so anyone else (or a button for replaced picks) gets a
    private answer and the post stays as it is. An old button on the current picks changes nothing but redraws the post,
    which repairs one that Discord failed to update."""
    store = santa(interaction).store
    recipient = store.recipient_of_gift(gift_id)
    if recipient is not None and interaction.user.id != recipient:
        await reply(interaction, NOT_YOURS)
        return
    if store.phase() == db.REVEALED:
        await reply(interaction, EVENT_OVER)
        return
    if recipient is not None:
        apply(store)
    gift = store.gift_to(recipient) if recipient is not None else None
    if gift is None:                  # replaced picks have a new id, so their old buttons find nothing
        await reply(interaction, OUT_OF_DATE)
        return
    card, view = gift_card(gift, recipient)
    await interaction.response.edit_message(embed=card, view=view)


class AcceptButton(discord.ui.DynamicItem[discord.ui.Button], template=r"santa:accept:(?P<gift>\d+):(?P<pick>\d)"):
    def __init__(self, gift_id: int, pick: int):
        super().__init__(discord.ui.Button(label="Accept", emoji="✅", style=discord.ButtonStyle.success,
                                           custom_id=f"santa:accept:{gift_id}:{pick}"))
        self.gift_id, self.pick = gift_id, pick

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["gift"]), int(match["pick"]))

    async def callback(self, interaction: discord.Interaction):
        await _answer(interaction, self.gift_id,
                      lambda store: store.accept(interaction.user.id, self.gift_id, self.pick))


class RerollButton(discord.ui.DynamicItem[discord.ui.Button], template=r"santa:reroll:(?P<gift>\d+):(?P<pick>\d)"):
    def __init__(self, gift_id: int, pick: int):
        super().__init__(discord.ui.Button(label="Already Seen It", emoji="🔄", style=discord.ButtonStyle.secondary,
                                           custom_id=f"santa:reroll:{gift_id}:{pick}"))
        self.gift_id, self.pick = gift_id, pick

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["gift"]), int(match["pick"]))

    async def callback(self, interaction: discord.Interaction):
        outcomes = []
        await _answer(interaction, self.gift_id,
                      lambda store: outcomes.append(store.reroll(interaction.user.id, self.gift_id, self.pick)))
        if "exhausted" in outcomes:
            await santa(interaction).tell_santa_all_seen(self.gift_id)


class GuessButton(discord.ui.DynamicItem[discord.ui.Button], template=r"santa:guess:(?P<recipient>\d+)"):
    def __init__(self, recipient_id: int):
        super().__init__(discord.ui.Button(label="Guess My Santa", emoji="🕵️", style=discord.ButtonStyle.primary,
                                           custom_id=f"santa:guess:{recipient_id}"))
        self.recipient_id = recipient_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["recipient"]))

    async def callback(self, interaction: discord.Interaction):
        store = santa(interaction).store
        if interaction.user.id != self.recipient_id:
            await reply(interaction, NOT_YOURS)
            return
        person = store.person(self.recipient_id)
        if store.phase() == db.REVEALED:
            await reply(interaction, EVENT_OVER)
        elif person is None or person["thread_id"] != interaction.channel_id:
            await reply(interaction, OUT_OF_DATE)                  # a thread from an earlier event
        else:
            await interaction.response.send_modal(SantaGuessForm(person["santa_guess_id"]))
