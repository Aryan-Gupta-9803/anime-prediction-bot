"""What members see of Secret Santa: the hub, the forms, the DMs and the buttons in the watch threads.

The hub, DM and thread buttons have fixed ids, so they keep working after the bot restarts. Greying out a button is only
cosmetic, and thread buttons are visible to everyone: every handler checks again who may do what.
"""
import logging
import random
from datetime import datetime

import discord

import santa_db as db
import style
from common import SafeModal, reply
from textutil import clip, esc

log = logging.getLogger("predictionbot")

CONTACT = "Any issues or clarifications? DM @emperorary"       # on every message a member can see
LURK_WARNING = "Reading is invisible, but commenting, reacting or following the thread shows your name."
OUT_OF_DATE = "That button is out of date. Use the newest post in this thread."
FROM_BEFORE = "That button is from before the update. Use **Rate** on the newest post here once the host has posted it."
EVENT_OVER = "The event is over."
NOT_YOURS = "Only the person this thread is for can use that button."

WELCOMES = (
    "{name} decided to cosplay an anonymous santa this year!",
    "Let's all welcome the secret-but-not-so-secret {name}!",
    "The summoning circle malfunctioned. It produced {name}. Welcome.",
    "{name} just got isekai'd in the christmas event with a fantasy-ish name!",
    "{name} rolled up to the event with a funny name and a bottle of rum!",
    "Server Grand Master: {name} has unlocked the Suspiciously Festive NPC class.",
    "{name} has entered the realm. Hide your socks!",
    "A level 1 elf named {name} has joined the santa gift factory.",
    "The Demon King felt a disturbance. {name} joined Secret Santa.",
    'The Exiled {name} Enjoys an Unrestrained Secret Santa: They Can Give "Rent-a-Girlfriend" Not Only to People, But '
    "Also to Everything, and They Can Unlock the Aliases at Any Time of Their Will, But are the Rest Okay?",
)


def santa(interaction: discord.Interaction):
    """The running Secret Santa cog (cogs/santa.py)."""
    return interaction.client.get_cog("Santa")


def signed(text: str) -> str:
    """A plain message with the contact line under it."""
    return f"{text}\n-# {CONTACT}"


async def say(interaction: discord.Interaction, text: str):
    """A private answer to a member."""
    await reply(interaction, signed(text))


def welcome_text(user_id: int) -> str:
    return signed(random.choice(WELCOMES).format(name=f"<@{user_id}>"))


def embed(title: str, text: str) -> discord.Embed:
    return style.embed(title, (None, [text]), footer=CONTACT)


def stamp(moment: datetime) -> str:
    """A time Discord shows in each reader's own timezone."""
    seconds = int(moment.timestamp())
    return f"<t:{seconds}:f> (<t:{seconds}:R>)"


def when_posted(store) -> str:
    due = store.get("deliver_at")
    if due:
        return f"Next posting in the forum: {stamp(datetime.fromisoformat(due))}"
    return "It appears in the forum once the host posts it."


def _field(card: discord.Embed, name: str, value: str):
    card.add_field(name=name, value=clip(value, 1024), inline=False)


# ---- the hub ----------------------------------------------------------------------------------------------------------

OPEN_BUTTONS = {db.SIGNUP: {"santa:register"}, db.GIFTING: {"santa:match", "santa:gift"}, db.REVEALED: set()}


def hub_embed(store) -> discord.Embed:
    phase = store.phase()
    if phase == db.SIGNUP:
        text = (
            "**Sign-ups are open!** Press **Register** and choose a secret alias: you'll sign your gift with it, so make "
            "it a hint to who you are. Add your AniList or MyAnimeList link (no account? list your top 10 anime) and "
            "what you like and dislike.\n\n"
            "Matches come after sign-ups close."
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
            "🔍 **View My Match**: who you're gifting, their anime list and tastes\n"
            "🎁 **Submit Gift**: one anime for them, and a note if you like\n\n"
            f"Receivers rate their gift out of {db.MAX_RATING} and guess their Santa. A Santa earns that rating in "
            f"points; a right guess earns {db.GUESS_POINTS} points.\n\n" + threads
        )
    else:
        text = "The exchange is over and everyone has been revealed. Thanks for playing!"
    return embed("🎅 Secret Santa Hub", text)


class _Buttons(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def on_error(self, interaction, error, item):
        log.error("Secret Santa button failed", exc_info=error)
        await say(interaction, "Something went wrong. Try once more.")


class HubView(_Buttons):
    def __init__(self, phase: str = None):
        super().__init__()
        if phase:
            for item in self.children:
                item.disabled = item.custom_id not in OPEN_BUTTONS[phase]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if str(interaction.message.id) == santa(interaction).store.get("hub_message_id"):
            return True
        await say(interaction, "This hub is no longer in use. Look for the newer one.")
        return False

    @discord.ui.button(label="Register", emoji="📝", style=discord.ButtonStyle.success, custom_id="santa:register")
    async def register(self, interaction: discord.Interaction, button):
        cog = santa(interaction)
        if cog.store.phase() != db.SIGNUP:
            await say(interaction, "Sign-ups are closed: matches are already out.")
            return
        person = cog.store.person(interaction.user.id)
        values = cog.drafts.get((interaction.user.id, "register"))
        if values is None:
            columns = ("codename", "link", "top10", "likes", "dislikes")
            values = tuple(person[c] for c in columns) if person else ("",) * len(columns)
        await interaction.response.send_modal(RegisterForm(*values))

    @discord.ui.button(label="View My Match", emoji="🔍", style=discord.ButtonStyle.primary, custom_id="santa:match")
    async def view_match(self, interaction: discord.Interaction, button):
        store = santa(interaction).store
        if store.phase() == db.SIGNUP:
            await say(interaction, "Matches aren't out yet.")
        elif store.match(interaction.user.id) is None:
            await say(interaction, "You're not part of this exchange.")
        else:
            await reply(interaction, embed=match_card(store, interaction.user.id))

    @discord.ui.button(label="Submit Gift", emoji="🎁", style=discord.ButtonStyle.primary, custom_id="santa:gift")
    async def submit_gift(self, interaction: discord.Interaction, button):
        await open_gift_form(interaction)


class DMView(_Buttons):
    """Under every DM, so a gift can be sent without going back to the server."""

    @discord.ui.button(label="Send Gift", emoji="🎁", style=discord.ButtonStyle.primary, custom_id="santa:dm:gift")
    async def send_gift(self, interaction: discord.Interaction, button):
        await open_gift_form(interaction)


async def open_gift_form(interaction: discord.Interaction):
    cog, user_id = santa(interaction), interaction.user.id
    problem = cog.store.submit_problem(user_id)
    if problem:
        await say(interaction, problem)
        return
    values = cog.drafts.get((user_id, "gift"))
    if values is None:
        gift = cog.store.gift_from(user_id)
        seen = gift and gift["reroll"] and gift["state"] == "delivered"
        values = (gift["anime"], gift["note"]) if gift and not gift["by_host"] and not seen else ("", "")
    await interaction.response.send_modal(GiftForm(*values, receiver=cog.store.match(user_id)["name"]))


# ---- a Santa's match ---------------------------------------------------------------------------------------------------

def _list_fields(card: discord.Embed, whose: str, person):
    """What someone has watched: their list link, their typed top 10, or both."""
    if person["link"] or not person["top10"]:
        _field(card, f"{whose} anime list", person["link"] or "No link given.")
    if person["top10"]:
        _field(card, f"{whose} top 10 anime", esc(person["top10"]))


def _taste_fields(card: discord.Embed, person):
    _list_fields(card, "Their", person)
    _field(card, "Likes", esc(person["likes"]))
    _field(card, "Dislikes", esc(person["dislikes"]) or "-")


def taste_card(person) -> discord.Embed:
    """What the owner needs to pick an anime for someone. Says nothing about their Santa or their alias."""
    card = embed(f"Picking for {esc(person['name'])}", "Run `/santa-gift` again with an anime to give it.")
    _taste_fields(card, person)
    return card


def match_card(store, santa_id: int) -> discord.Embed:
    """Everything a Santa needs: who they gift, where to check what's been watched, and how their gift stands."""
    match = store.match(santa_id)
    card = embed(f"You're gifting: {esc(match['name'])}", f"<@{match['user_id']}>. Keep it to yourself!")
    _taste_fields(card, match)
    _field(card, "Your gift", _santa_line(store, santa_id))
    if match["thread_id"]:
        _field(card, "Their thread", f"<#{match['thread_id']}>\n{LURK_WARNING}")
    return card


def dm_card(store, user_id: int) -> discord.Embed:
    """The card under every DM."""
    phase = store.phase()
    if phase == db.GIFTING and store.match(user_id) is not None:
        return match_card(store, user_id)
    if phase == db.REVEALED:
        return embed("🎁 Your Secret Santa gift", "The event is over. Thanks for playing!")
    return embed("🎁 Your Secret Santa gift", "After the shuffle, press **Send Gift** below to send your anime.")


def _santa_line(store, santa_id: int) -> str:
    gift = store.gift_from(santa_id)
    if gift is None:
        return "Not sent yet. Press **Submit Gift** on the hub, or **Send Gift** in my DM."
    rating = f"They rated it {gift['rating']}/{db.MAX_RATING}." if gift["rating"] else "Not rated yet."
    if gift["reroll"] and gift["state"] == "delivered":
        return (f"They've already seen **{esc(gift['anime'])}**. Press **Submit Gift** on the hub, or **Send Gift** in my "
                "DM, to send a different one.")
    if gift["by_host"]:
        where = ("It's waiting to be posted; send your own before then to replace it." if gift["state"] == "queued"
                 else f"It's in their thread, so you earn no points for it. {rating}")
        return f"The host stepped in with **{esc(gift['anime'])}**.\n{where}"
    if gift["state"] == "queued":
        return f"**{esc(gift['anime'])}** is waiting to be posted. {when_posted(store)}"
    return f"**{esc(gift['anime'])}**\nIn their thread. {rating}"


# ---- /santa-help and /santa-status -----------------------------------------------------------------------------------

def help_card(store, owner: bool) -> discord.Embed:
    card = style.embed(
        "🎅 Secret Santa help",
        ("How it works", [
            "1. **Register** on the hub: choose a secret alias that hints at who you are, add your AniList or "
            "MyAnimeList link (no account? leave it empty and list your top 10 anime), and say what you like and "
            "dislike.",
            "2. After the shuffle, **View My Match** shows who you're gifting. Use **Submit Gift** on the hub, or **Send "
            "Gift** in my DM, to send them one anime and a note if you like.",
            "3. When the watch threads open you get your own in the forum, with your gift signed by your Santa's alias. "
            "Share how the watching goes, then **Rate** it and **Guess My Santa** there.",
            "4. At the reveal every Santa is named and the leaderboard is posted.",
        ]),
        ("Points", [
            f"- Santa: the rating your anime gets, 1 to {db.MAX_RATING}.",
            f"- Receiver: {db.GUESS_POINTS} points for guessing your Santa. An unrated gift scores nothing.",
        ]),
        ("Good to know", [
            "- You can change your rating and your guess until the reveal. Your gift can change until it is posted.",
            "- If a Santa goes quiet, the host may pick the anime. That pick earns no Santa points; you can still guess "
            "your Santa.",
            f"- Santas, stay hidden: {LURK_WARNING[0].lower()}{LURK_WARNING[1:]}",
            "- Closed direct messages are fine: the hub buttons show everything. Allow DMs from server members to get "
            "updates.",
        ]),
        ("Commands (only you see the answers)", [
            "`/santa-status` your own sign-up, match, gift and thread",
            "`/santa-help` this guide",
        ]),
        footer=CONTACT + ("\nYou run this event: /santa-admin manages it." if owner else ""),
    )
    if store.get("hub_channel_id"):
        _field(card, "Where", f"Hub: <#{store.get('hub_channel_id')}> · Watch threads: <#{store.get('forum_id')}>")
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
    card = embed(title, f"Your alias: **{esc(me['codename'])}**")
    if me["dm_ok"] == 0 and phase != db.REVEALED:
        _field(card, "Direct messages", "⚠️ I can't DM you. The hub buttons still work; to get updates, allow direct "
                                        "messages from server members (server name → Privacy Settings).")
    if phase == db.SIGNUP:
        _list_fields(card, "Your", me)
        _field(card, "You like", esc(me["likes"]))
        _field(card, "You dislike", esc(me["dislikes"]) or "-")
        _field(card, "Next", f"Waiting for the shuffle. Until then, **Register** on the hub in <#{hub}> changes your "
                             "sign-up.")
    elif phase == db.GIFTING:
        match = store.match(user_id)
        gifting = f"**{esc(match['name'])}** (<@{match['user_id']}>)"
        if match["thread_id"]:
            gifting += f": <#{match['thread_id']}>"
        _field(card, "You're gifting", f"{gifting}\n{_santa_line(store, user_id)}")
        _field(card, "Your thread", _thread_line(store, me))
    else:
        rows = store.reveal_rows()
        gave = next(r for r in rows if r["santa_id"] == user_id)
        got = next(r for r in rows if r["recipient_id"] == user_id)
        text = f"You gifted **{esc(gave['recipient'])}**."
        if gave["state"] == "delivered":
            rating = f"{gave['rating']}/{db.MAX_RATING}" if gave["rating"] else "not rated"
            if gave["by_host"]:
                text += f"\nThe host stepped in with {esc(gave['anime'])}: {rating} (no points for you)"
            else:
                text += f"\n{esc(gave['anime'])}: {rating}"
        _field(card, "As a Santa", text)
        text = f"Your Santa was **{esc(got['santa'])}** ({esc(got['alias'])})."
        if got["santa_guess_name"] is not None:
            text += ("\nYou found them ✅" if got["santa_guess_id"] == got["santa_id"]
                     else f"\nYou guessed {esc(got['santa_guess_name'])} ❌")
        _field(card, "As a receiver", text)
        _field(card, "Your points", style.pts(db.points(rows)[user_id]))
    return card


def _thread_line(store, me) -> str:
    if not me["thread_id"]:
        due = store.get("deliver_at")
        return "Not open yet." + (f" {when_posted(store)}" if due else "")
    item = store.incoming(me["user_id"])
    arrived = item["state"] == "delivered"
    if not arrived:                                  # the same words whether or not one is waiting: it stays a surprise
        state = "Waiting for your Santa's gift."
    else:
        rating = (f"You rated it **{item['rating']}/{db.MAX_RATING}**." if item["rating"]
                  else "Not rated yet: **Rate** is there.")
        sender = f"**{esc(item['alias'])}**"
        if item["by_host"]:
            sender = f"the host, standing in for {sender}"
        state = f"**{esc(item['anime'])}** from {sender}. {rating}"
    lines = [f"<#{me['thread_id']}>", state]
    if guess := store.person(me["santa_guess_id"]):
        lines.append(f"Your Santa guess: **{esc(guess['name'])}**")
    elif arrived:                                    # the button comes with the gift
        lines.append("No guess yet: **Guess My Santa** is there.")
    return "\n".join(lines)


# ---- forms -------------------------------------------------------------------------------------------------------------

def _box(form, label: str, component, description: str = None):
    form.add_item(discord.ui.Label(text=label, description=description, component=component))
    return component


def _text(value: str, paragraph: bool = False, **options) -> discord.ui.TextInput:
    style_ = discord.TextStyle.paragraph if paragraph else discord.TextStyle.short
    return discord.ui.TextInput(style=style_, default=value or None, **options)


class _Form(SafeModal):
    async def on_error(self, interaction, error):
        log.error("Secret Santa form %s failed", type(self).__name__, exc_info=error)
        await say(interaction, "Something went wrong while saving that, and it may not have gone through. Try once more.")


async def _refuse(interaction, kind: str, typed: tuple, problem: str):
    """Turns a form down but keeps what was typed for the next try."""
    santa(interaction).drafts[(interaction.user.id, kind)] = typed
    await say(interaction, f"{problem} Press the button again; what you typed is still there.")


class RegisterForm(_Form, title="Secret Santa sign-up"):
    def __init__(self, alias: str, link: str, top10: str, likes: str, dislikes: str):
        super().__init__()
        self.alias = _box(self, "Secret alias (not your username!)", _text(alias, min_length=2, max_length=32),
                          "You sign your gift with it: make it a hint to who you are")
        self.link = _box(self, "Your AniList or MyAnimeList link",
                         _text(link, max_length=200, required=False, placeholder="https://anilist.co/user/yourname"),
                         "So your Santa can see what you've watched")
        self.top10 = _box(self, "No list link? Your top 10 anime", _text(top10, True, max_length=800, required=False),
                          "Needed if the link above is empty. One per line")
        self.likes = _box(self, "Anime you like (genres, favourites)", _text(likes, True, max_length=800))
        self.dislikes = _box(self, "Anime you dislike or want to avoid", _text(dislikes, True, max_length=800, required=False))

    async def on_submit(self, interaction: discord.Interaction):
        cog, user = santa(interaction), interaction.user
        typed = (self.alias.value, self.link.value, self.top10.value, self.likes.value, self.dislikes.value)
        alias, link, top10, likes, dislikes = typed
        problem, new = cog.store.register(user.id, user.display_name, alias, link, likes, dislikes,
                                          username=user.name, top10=top10)
        if problem:
            await _refuse(interaction, "register", typed, problem)
            return
        cog.drafts.pop((user.id, "register"), None)
        await interaction.response.defer(ephemeral=True, thinking=True)          # the DM can take a moment
        person = cog.store.person(user.id)
        alias = esc(person["codename"])
        reached = person["dm_ok"] == 1 or await cog.dm(
            user.id, f"🎅 You're in the Secret Santa as **{alias}**. I'll message you here with your match and updates."
        )
        text = f"You're in as **{alias}**. Press **Register** again to change anything before the shuffle."
        if not reached:
            text += ("\n⚠️ **I couldn't DM you.** The hub buttons still work; to get updates, allow direct messages from "
                     "server members (server name → Privacy Settings), then press **Register** and submit again.")
        await say(interaction, text)
        if new:
            await cog.welcome(user.id)


class GiftForm(_Form, title="Wrap your gift"):
    def __init__(self, anime: str, note: str, receiver: str):
        super().__init__(title=clip(f"Gift for {receiver}", 45))
        self.anime = _box(self, "One anime for them", _text(anime, max_length=100, placeholder="Frieren"))
        self.note = _box(self, "A note for them (optional, stay secret!)", _text(note, True, max_length=500, required=False))

    async def on_submit(self, interaction: discord.Interaction):
        cog, user_id = santa(interaction), interaction.user.id
        typed = (self.anime.value, self.note.value)
        if cog.releasing.locked():
            problem = "The threads are being posted right now. Try again in a minute."
        else:
            problem = cog.store.submit(user_id, *typed)
        if problem:
            await _refuse(interaction, "gift", typed, problem)
            return
        cog.drafts.pop((user_id, "gift"), None)
        if not cog.store.gift_from(user_id)["reroll"]:
            await say(interaction, f"Wrapped! {when_posted(cog.store)}\nYou can change it until it's posted.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)          # posting can take a moment
        thread_id = await cog.post_replacement(cog.store.match(user_id)["user_id"])
        if thread_id:
            await say(interaction, f"Sent! The new one is in their thread: <#{thread_id}>\n{LURK_WARNING}")
        else:
            await say(interaction, "Saved, but I couldn't post it just now. It goes out when the host presses Post Now.")


class RateForm(_Form, title="Rate your gift"):
    def __init__(self, chosen: "int | None", by_host: bool):
        super().__init__()
        about = ("The host picked this one, so it earns no points" if by_host
                 else "Your Santa earns this many points. You can change it until the reveal")
        self.rating = _box(self, "Your rating", discord.ui.Select(placeholder="Pick a score", options=[
            discord.SelectOption(label=f"{n}/{db.MAX_RATING}", value=str(n), default=n == chosen)
            for n in range(1, db.MAX_RATING + 1)
        ]), about)

    async def on_submit(self, interaction: discord.Interaction):
        store, user_id = santa(interaction).store, interaction.user.id
        person = store.person(user_id)
        if person is None or person["thread_id"] != interaction.channel_id:      # the event changed while it was open
            await say(interaction, OUT_OF_DATE)
            return
        problem = store.rate(user_id, int(self.rating.values[0]))
        if problem:
            await say(interaction, problem)
            return
        card, view = gift_card(store.incoming(user_id))
        try:
            await interaction.response.edit_message(embed=card, view=view)
        except discord.HTTPException as e:                 # the rating is saved either way
            log.warning("Couldn't redraw a rated Secret Santa gift: %s", e)
            await say(interaction, f"Saved: you rated it {self.rating.values[0]}/{db.MAX_RATING}.")


class SantaGuessForm(_Form, title="Who is your Santa?"):
    def __init__(self, chosen: "int | None"):
        super().__init__()
        defaults = [discord.Object(chosen, type=discord.User)] if chosen else []
        self.guess = _box(self, "Your guess",
                          discord.ui.UserSelect(required=True, default_values=defaults, placeholder="Pick a member"),
                          "You can change it until the reveal")

    async def on_submit(self, interaction: discord.Interaction):
        store = santa(interaction).store
        guess = self.guess.values[0].id if self.guess.values else None
        problem = store.guess_santa(interaction.user.id, guess)
        if problem:
            await say(interaction, problem)
            return
        await say(interaction, f"Noted: you think **{esc(store.person(guess)['name'])}** is your Santa. "
                               "You can change it until the reveal.")


# ---- the watch threads ------------------------------------------------------------------------------------------------

def opening_text(recipient_id: int) -> str:
    return (f"<@{recipient_id}>, this is your Secret Santa thread. Share your watching experience here.\n"
            f"-# Santas: {LURK_WARNING[0].lower()}{LURK_WARNING[1:]}")


def gift_text(recipient_id: int, by_host: bool, replaces: bool) -> str:
    what = "a gift from the host" if by_host else "your Santa's gift"
    text = f"<@{recipient_id}>, {what} is here!"
    return text + " It replaces the one you'd already seen." if replaces else text


def gift_card(item):
    """(embed, buttons or None) showing a roster() row's gift, or that it is still to come."""
    if item["anime"] is None:
        return embed("🎄 Your gift is on its way", "Your Santa hasn't sent it yet. It will arrive in this thread."), None
    lines = [f"**{esc(item['anime'])}**"]
    if item["note"]:
        lines.append(f"\n💌 {esc(item['note'])}")
    lines.append(f"\n⭐ Rated **{item['rating']}/{db.MAX_RATING}**" if item["rating"]
                 else "\n⭐ Not rated yet: press **Rate** once you've watched it.")
    view = discord.ui.View(timeout=None)
    view.add_item(RateButton(item["recipient_id"]))
    view.add_item(GuessButton(item["recipient_id"]))
    title = f"🎄 A gift from {esc(item['alias'])}"
    if item["by_host"]:                      # the alias stays: it's still the hint for guessing their Santa
        title = "🎄 A gift from the host"
        lines.insert(0, f"Standing in for your Santa, **{esc(item['alias'])}**.\n")
    return embed(title, "\n".join(lines)), view


async def _receiver_may(interaction: discord.Interaction, recipient_id: int):
    """The receiver's own record if this thread button is theirs to use; otherwise tells them why not."""
    store = santa(interaction).store
    if interaction.user.id != recipient_id:
        await say(interaction, NOT_YOURS)
        return None
    person = store.person(recipient_id)
    if store.phase() == db.REVEALED:
        await say(interaction, EVENT_OVER)
    elif person is None or person["thread_id"] != interaction.channel_id:
        await say(interaction, OUT_OF_DATE)                  # a thread from an earlier event
    else:
        return person
    return None


class RateButton(discord.ui.DynamicItem[discord.ui.Button], template=r"santa:rate:(?P<recipient>\d+)"):
    def __init__(self, recipient_id: int):
        super().__init__(discord.ui.Button(label="Rate", emoji="⭐", style=discord.ButtonStyle.success,
                                           custom_id=f"santa:rate:{recipient_id}"))
        self.recipient_id = recipient_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["recipient"]))

    async def callback(self, interaction: discord.Interaction):
        if await _receiver_may(interaction, self.recipient_id) is None:
            return
        gift = santa(interaction).store.gift_to(self.recipient_id)
        if gift is None:
            await say(interaction, OUT_OF_DATE)
            return
        await interaction.response.send_modal(RateForm(gift["rating"], gift["by_host"]))


class GuessButton(discord.ui.DynamicItem[discord.ui.Button], template=r"santa:guess:(?P<recipient>\d+)"):
    def __init__(self, recipient_id: int):
        super().__init__(discord.ui.Button(label="Guess My Santa", emoji="🕵️", style=discord.ButtonStyle.primary,
                                           custom_id=f"santa:guess:{recipient_id}"))
        self.recipient_id = recipient_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["recipient"]))

    async def callback(self, interaction: discord.Interaction):
        person = await _receiver_may(interaction, self.recipient_id)
        if person is not None:
            await interaction.response.send_modal(SantaGuessForm(person["santa_guess_id"]))


class FirstVersionButton(discord.ui.DynamicItem[discord.ui.Button],
                         template=r"santa:(?P<what>accept|reroll):(?P<gift>\d+):(?P<pick>\d)"):
    """Accept / Already Seen It on posts made before the update: they answer instead of failing silently."""

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item)

    async def callback(self, interaction: discord.Interaction):
        await say(interaction, FROM_BEFORE)
