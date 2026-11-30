"""Secret Santa: the organiser's commands, the watch threads, direct messages and backups. Members use the hub and the
threads (santa_ui.py); the owner's command center is santa_admin.py.

Only the bot's owner can start an event, remove someone or use the command center; /santa-help and /santa-status are
for everyone. Nothing is posted in the forum unless the owner triggers it, now or at a time they set. No hub post or
command answer shows who is gifting whom before the reveal.
"""
import asyncio
import io
import logging
import os
from datetime import datetime, timedelta, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from discord.utils import escape_markdown as esc

import santa_admin
import santa_db as db
import santa_ui
import style
from common import ConfirmView, missing_permissions, reply
from textutil import clip

log = logging.getLogger("predictionbot")

BACKUP_EVERY = timedelta(hours=1)      # at most this often for ordinary changes; shuffle, posting and reveal send one at once
SEND_ERRORS = (discord.HTTPException, aiohttp.ClientError, OSError)
HUB_PERMS = ("view_channel", "send_messages", "embed_links")
FORUM_PERMS = ("view_channel", "send_messages", "send_messages_in_threads", "embed_links")
NOT_POSTED = "I couldn't post in the announcements channel; check that I can view it, send messages and embed links there."
START_FIRST = "Start the event first: `/santa-start` with the announcements channel and the forum."
WRONG_STAGE = "Threads can only be posted after the shuffle and before the reveal."
STILL_SENDING = "Messages are still being sent. Wait for that to finish, then try again."
TIME_HELP = "Type a time in India time such as `20:00` or `24-12 20:00` (day-month)."
PINGS = discord.AllowedMentions(users=True, roles=False, everyone=False)
MEMBER_COMMANDS = {"santa-help", "santa-status"}      # everything else is the owner's


def names(people: list) -> str:
    return clip(", ".join(esc(p["name"]) for p in people), 600)


def couldnt_dm(people: list) -> str:
    return f"\nCouldn't DM: {names(people)}." if people else ""


def reveal_entries(rows: list) -> list:
    """The master list: one block of text per Santa, then who guessed right."""
    entries, right_santas, right_receivers = [], [], []
    for r in rows:
        santa, recipient = esc(r["santa"]), esc(r["recipient"])
        entry = f"🎅 **{santa}** → {esc(r['codename'])} is **{recipient}**"
        if r["picks"] is None:
            entry += "\nNo gift was sent."
        else:
            picks = [esc(p) for p in db.picks_of(r)]
            if r["state"] == "accepted":
                picks[r["current"] - 1] += " ✅"
            entry += "\nPicks: " + " · ".join(picks)
        if r["guess_name"] is not None:
            right = r["guess_id"] == r["recipient_id"]
            entry += f"\nSanta guessed {esc(r['guess_name'])} {'✅' if right else '❌'}"
            right_santas += [f"**{santa}**"] if right else []
        if r["santa_guess_name"] is not None:
            right = r["santa_guess_id"] == r["santa_id"]
            entry += f"\n{recipient} guessed {esc(r['santa_guess_name'])} {'✅' if right else '❌'}"
            right_receivers += [f"**{recipient}**"] if right else []
        entries.append(entry + "\n")
    # shortcut: each of these is one line, cut off past about 80 long names; split them if events get that big
    entries.append(f"🏆 Santas who guessed right: {', '.join(right_santas) or 'nobody'}")
    entries.append(f"🕵️ Found their Santa: {', '.join(right_receivers) or 'nobody'}")
    return entries


class Santa(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.store = None
        self.drafts = {}              # (user id, form) -> what they typed, when a form was refused
        self.releasing = asyncio.Lock()      # one posting run at a time, and no picks change during it
        self.nudging = asyncio.Lock()        # one Remind or Check DMs at a time, so nobody is messaged twice
        self.last_backup = None
        self.backup_error = None

    async def cog_load(self):
        self.store = db.Store(os.path.join(os.environ.get("DATA_DIR", "data"), "santa.db"))
        self.bot.add_view(santa_ui.HubView())
        self.bot.add_view(santa_admin.AdminView())
        self.bot.add_dynamic_items(santa_ui.AcceptButton, santa_ui.RerollButton, santa_ui.GuessButton)
        self.clock.start()

    def cog_unload(self):
        self.clock.cancel()
        self.store.close()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Applies to every command here (not to the members' buttons)."""
        if interaction.command.name in MEMBER_COMMANDS or await self.bot.is_owner(interaction.user):
            return True
        raise app_commands.CheckFailure("Only the bot's owner can use the Secret Santa commands.")

    # ---- the announcements channel (where the hub is) -----------------------------------------------------------------------------------------------

    def _channel(self, setting: str):
        channel_id = self.store.get(setting)
        return self.bot.get_channel(int(channel_id)) if channel_id else None

    async def post(self, **message) -> bool:
        """Posts in the announcements channel. False if that didn't work."""
        channel = self._channel("hub_channel_id")
        if channel is None:
            return False
        try:
            await channel.send(**message)
        except SEND_ERRORS as e:
            log.warning("Couldn't post in the Secret Santa announcements channel: %s", e)
            return False
        return True

    async def ping_everyone(self, text: str) -> bool:
        """The same notice to all participants. It never singles anyone out, so it can't give a match away."""
        batches = [[]]
        for person in self.store.people():
            if len(batches[-1]) == 75:        # 75 mentions plus the notice stays under 2000 characters
                batches.append([])
            batches[-1].append(f"<@{person['user_id']}>")
        sent = True
        for number, batch in enumerate(batches):
            sent &= await self.post(content=(f"{text}\n" if number == 0 else "") + " ".join(batch), allowed_mentions=PINGS)
        return sent

    async def refresh_hub(self):
        channel, message_id = self._channel("hub_channel_id"), self.store.get("hub_message_id")
        if channel is None or not message_id:
            return
        try:
            await channel.get_partial_message(int(message_id)).edit(
                embed=santa_ui.hub_embed(self.store), view=santa_ui.HubView(self.store.phase())
            )
        except SEND_ERRORS as e:
            log.warning("Couldn't update the Secret Santa hub: %s", e)

    async def close_hub(self, why: str):
        """Takes the buttons off the current hub message."""
        channel, message_id = self._channel("hub_channel_id"), self.store.get("hub_message_id")
        if channel is None or not message_id:
            return
        try:
            await channel.get_partial_message(int(message_id)).edit(
                embed=santa_ui.embed("🎅 Secret Santa Hub", why), view=None
            )
        except SEND_ERRORS as e:
            log.warning("Couldn't close the old Secret Santa hub: %s", e)

    # ---- direct messages -----------------------------------------------------------------------------------------------

    async def dm(self, user_id: int, text: str, embed: discord.Embed = None) -> bool:
        """Messages a member privately. Never raises; remembers who has DMs closed."""
        try:
            channel = await self.bot.create_dm(discord.Object(id=user_id))
            await channel.send(text, embed=embed)
        except SEND_ERRORS as e:
            log.warning("Couldn't DM a Secret Santa member: %s", e)
            if isinstance(e, discord.Forbidden):
                self.store.set_dm(user_id, False)
            return False
        self.store.set_dm(user_id, True)
        return True

    async def dm_each(self, messages: list) -> list:
        """Sends [(person, text, embed)] and returns the people who couldn't be reached."""
        return [person for person, text, embed in messages if not await self.dm(person["user_id"], text, embed)]

    async def tell_santa_all_seen(self, gift_id: int):
        santa_id = self.store.santa_of_gift(gift_id)
        if santa_id is None:
            return
        match = self.store.match(santa_id)
        await self.dm(santa_id, f"🔄 **{esc(match['codename'])}** ({esc(match['name'])}) has seen all your picks. Press "
                                "**Submit Gift** on the hub to send new ones.")

    # ---- the watch threads ---------------------------------------------------------------------------------------------

    async def _thread(self, thread_id: int):
        return self.bot.get_channel(thread_id) or await self.bot.fetch_channel(thread_id)

    async def _post_gift(self, forum: discord.ForumChannel, item):
        """Puts one gift in its recipient's thread, making the thread the first time (or again if it was deleted)."""
        recipient, thread_id = item["recipient_id"], item["thread_id"]
        card, view = santa_ui.gift_card(dict(item, state="delivered"), recipient)
        if thread_id:
            try:
                thread = await self._thread(thread_id)
                await thread.send(santa_ui.new_picks_text(recipient), embed=card, view=view, allowed_mentions=PINGS)
            except discord.NotFound:
                thread_id = None
        if not thread_id:
            made = await forum.create_thread(
                name=f"{item['recipient_name']} ({item['codename']})"[:100], content=santa_ui.opening_text(recipient),
                embed=card, view=view, allowed_mentions=PINGS, auto_archive_duration=10080,       # a week
            )
            thread_id = made.thread.id
        self.store.posted(item["id"], recipient, thread_id)
        return thread_id

    async def release(self, reason: str = "posting") -> str:
        """Posts every waiting gift in the forum and tells each of those Santas by DM. Returns what happened, which also
        goes to the owner with the backup (the only way to hear about a posting made at a set time). Whatever fails stays
        waiting."""
        messages = []                                       # to the Santas, sent once picks can be changed again
        async with self.releasing:
            if self.store.phase() != db.GIFTING:
                return WRONG_STAGE
            self.store.set("deliver_at", "")              # a posting uses up the set time
            ready = self.store.ready()
            if not ready:
                result = "Nothing was waiting."
            else:
                first, posted, problem = not self.store.opened(), 0, None
                forum = self._channel("forum_id")
                if not isinstance(forum, discord.ForumChannel):
                    ready_now, problem = [], "I can't find the forum. Run `/santa-start` with it again."
                else:
                    ready_now = ready
                for item in ready_now:
                    try:
                        thread_id = await self._post_gift(forum, item)
                    except SEND_ERRORS as e:
                        log.warning("Couldn't post a Secret Santa thread: %s", e)
                        problem = str(e)
                        continue
                    posted += 1
                    self.store.mark_open()
                    messages.append((self.store.person(item["santa_id"]),
                                     f"📮 Your picks are up! **{esc(item['codename'])}** is "
                                     f"**{esc(item['recipient_name'])}**: <#{thread_id}>\n{santa_ui.LURK_WARNING}", None))
                result = f"Posted {posted} of {len(ready)}."
                if problem:
                    result += f" The rest are still waiting: {problem}"
                if first and posted and not await self.ping_everyone(
                    f"🎄 **The watch threads are live in <#{forum.id}>!** Find yours. Santas: look for your codename."
                ):
                    result += f"\n{NOT_POSTED}"
        result += couldnt_dm(await self.dm_each(messages))
        await self.refresh_hub()
        await self.backup(f"{reason}: {result}")
        return clip(result, 1900)                         # Discord's message limit, whatever an error said

    def nothing_to_post(self) -> str:
        if self.store.phase() != db.GIFTING:
            return WRONG_STAGE
        missing = self.store.missing()
        return "Nothing is waiting to be posted." + (f"\nNo picks yet from: {names(missing)}." if missing else "")

    def posting_question(self) -> str:
        question = (f"Post the {len(self.store.ready())} waiting now? It can't be undone, and guesses lock once the "
                    "threads open.")
        missing = self.store.missing()
        if missing:
            question = (f"These Santas haven't sent picks yet: {names(missing)}.\n{question} The others go out when "
                        "you post again.")
        return question

    async def set_time(self, text: str) -> str:
        """Sets or cancels the posting time. Returns what happened."""
        if self.store.phase() != db.GIFTING:
            return WRONG_STAGE
        word, moment = text.strip().lower(), None
        if word != "cancel":
            try:
                moment = db.parse_when(word, datetime.now(timezone.utc))
            except ValueError:
                return f"I couldn't use that time. {TIME_HELP}"
            if self._channel("forum_id") is None:
                return "I can't find the forum. Run `/santa-start` with it again."
        self.store.set("deliver_at", moment.isoformat() if moment else "")
        await self.refresh_hub()
        if moment is None:
            return "Cancelled: no posting time is set."
        result = f"Posting set for {santa_ui.stamp(moment)}. The hub shows it."
        missing = self.store.missing()
        if missing:
            result += f"\nNo picks yet from: {names(missing)}."
        return result

    async def tick(self, now: datetime):
        """Run every minute: posts when the set time has passed (also one missed while offline), and backs up."""
        due = self.store.get("deliver_at")
        if due and self.store.phase() == db.GIFTING and datetime.fromisoformat(due) <= now:
            await self.release("set-time posting")
        if self.store.dirty() and (self.last_backup is None or now - self.last_backup >= BACKUP_EVERY):
            await self.backup("hourly", now)

    @tasks.loop(minutes=1)
    async def clock(self):
        try:
            await self.tick(datetime.now(timezone.utc))
        except Exception:      # noqa: BLE001 - an error must not stop all future postings
            log.exception("The Secret Santa clock failed; it will try again in a minute")

    @clock.before_loop
    async def _wait_until_ready(self):
        await self.bot.wait_until_ready()

    # ---- backups ---------------------------------------------------------------------------------------------------------

    async def backup(self, reason: str, now: datetime = None) -> bool:
        """Sends the Secret Santa database to the bot's owner by DM, never to a channel: it contains every match."""
        now = now or datetime.now(timezone.utc)
        try:
            info = await self.bot.application_info()
            owner = info.team.owner if info.team else info.owner
            await owner.send(
                clip(f"Secret Santa backup ({reason}). It contains every match.", 1900),
                file=discord.File(io.BytesIO(self.store.snapshot()), filename=f"santa-backup-{now:%Y%m%d-%H%M%S}.db"),
            )
        except Exception as e:      # noqa: BLE001 - shown on the command center; the event carries on
            self.backup_error = ("Discord wouldn't let me DM you." if isinstance(e, discord.Forbidden)
                                 else f"{type(e).__name__}: {e}")
            self.last_backup = now                         # try again in an hour, not every minute
            log.warning("Secret Santa backup failed: %s", self.backup_error)
            return False
        self.store.mark_backed_up()
        self.last_backup, self.backup_error = now, None
        return True

    async def final_backup(self):
        """On shutdown: sends anything not backed up yet."""
        if self.store.dirty():
            await asyncio.wait_for(self.backup("shutdown"), timeout=10)

    # ---- the actions (shared by the commands and the command center) ------------------------------------------------------

    def status_lines(self) -> list:
        store = self.store
        if self.backup_error:
            backup = f"⚠️ Backup failed: {self.backup_error}"
        elif self.last_backup:
            backup = f"Last backup sent to you: {santa_ui.stamp(self.last_backup)}"
        else:
            backup = "No backup sent since the bot started."
        if not store.get("hub_channel_id"):
            return ["**Not started.** Run `/santa-start` with the announcements channel and the forum.", backup]
        people, unreachable = store.people(), store.unreachable()
        lines = [f"Stage: **{store.phase()}**", f"Signed up: **{len(people)}**"]
        if unreachable:
            lines.append(f"Can't DM: {names(unreachable)}")
        if store.phase() == db.GIFTING:
            missing, exhausted = store.missing(), store.exhausted()
            lines.append(f"Santas who have sent picks: **{len(people) - len(missing)} of {len(people)}**")
            lines.append(f"Waiting to be posted: **{len(store.ready())}**")
            if missing:
                lines.append(f"No picks yet from: {names(missing)}")
            if exhausted:
                lines.append(f"Seen them all, waiting for new picks: {names(exhausted)}")
            lines.append(santa_ui.when_posted(store) if store.get("deliver_at") else "No posting time set.")
        lines.append(f"Announcements: <#{store.get('hub_channel_id')}> · Forum: <#{store.get('forum_id')}>")
        lines.append(backup)
        return lines

    async def do_shuffle(self) -> str:
        if not self.store.get("hub_channel_id"):
            return START_FIRST
        problem = self.store.shuffle()
        if problem:
            return problem
        await self.refresh_hub()
        posted = await self.ping_everyone("🔀 **Matches are out!** Press **View My Match** on the hub, then **Submit Gift**.")
        people = self.store.people()
        notice = (f"🔀 Matches are out! Send three to five anime with **Submit Gift** on the hub in "
                  f"<#{self.store.get('hub_channel_id')}>.")
        unreached = await self.dm_each(
            [(p, notice, santa_ui.match_card(self.store.match(p["user_id"]))) for p in people]
        )
        saved = await self.backup("shuffle")
        text = f"Shuffled {len(people)} people."
        if not posted:
            text += "\n" + NOT_POSTED
        if not saved:
            text += f"\n⚠️ The backup failed: {self.backup_error}"
        return text + couldnt_dm(unreached)

    async def do_remind(self) -> str:
        if self.store.phase() != db.GIFTING:
            return "Reminders are for after the shuffle and before the reveal."
        where = f"Press **Submit Gift** on the hub in <#{self.store.get('hub_channel_id')}>"
        messages = []
        for p in self.store.missing():
            codename = esc(self.store.match(p["user_id"])["codename"])
            messages.append((p, f"⏰ Reminder: your picks for **{codename}** are still missing. {where}.", None))
        for p in self.store.exhausted():
            codename = esc(self.store.match(p["user_id"])["codename"])
            messages.append((p, f"⏰ **{codename}** has seen all your picks. {where} to send new ones.", None))
        if not messages:
            return "Nobody needs a reminder."
        if self.nudging.locked():
            return STILL_SENDING
        async with self.nudging:
            unreached = await self.dm_each(messages)
        return f"Reminded {len(messages) - len(unreached)}." + couldnt_dm(unreached)

    async def do_check_dms(self) -> str:
        if self.nudging.locked():
            return STILL_SENDING
        if not self.store.people():
            return "Nobody has signed up yet."
        unconfirmed = self.store.unconfirmed_dms()
        if not unconfirmed:
            return "Everyone's DMs worked last time."
        hello = "👋 Secret Santa check: I can message you. Nothing to do."
        async with self.nudging:
            unreached = await self.dm_each([(p, hello, None) for p in unconfirmed])
        return f"Checked {len(unconfirmed)}: reached {len(unconfirmed) - len(unreached)}." + couldnt_dm(unreached)

    def do_remove(self, user_id) -> str:
        person = next((p for p in self.store.people() if str(p["user_id"]) == str(user_id)), None)
        if person is None:
            return "Nothing changed: choose a suggestion for someone who is signed up."
        if not self.store.remove(person["user_id"]):
            return "Nothing changed: the shuffle already happened."
        return f"Removed **{esc(person['name'])}**."

    async def do_reveal(self) -> str:
        async with self.releasing:
            if self.store.phase() != db.GIFTING:
                return "There's nothing to reveal."
            rows = self.store.reveal_rows()
            pages = style.paged("🎉 The Grand Reveal", reveal_entries(rows))
            for sent, page in enumerate(pages):
                if await self.post(embed=page):
                    continue
                if not sent:
                    return f"{NOT_POSTED} Nothing was revealed: fix it and reveal again."
                return (f"⚠️ The reveal stopped partway: {sent} of {len(pages)} messages are already visible in the "
                        f"announcements channel. {NOT_POSTED} The event is still open; reveal again to post the whole list.")
            self.store.finish()
            await self.refresh_hub()
            unreached = 0
            for r in rows:
                if not r["thread_id"]:
                    continue
                text = f"🎉 <@{r['recipient_id']}>, your Secret Santa was <@{r['santa_id']}>!"
                if r["santa_guess_name"] is not None:
                    text += (" You guessed right! ✅" if r["santa_guess_id"] == r["santa_id"]
                             else f" You guessed {esc(r['santa_guess_name'])} ❌")
                try:
                    await (await self._thread(r["thread_id"])).send(text, allowed_mentions=PINGS)
                except SEND_ERRORS as e:
                    log.warning("Couldn't reveal in a thread: %s", e)
                    unreached += 1
            await self.backup("reveal")
        result = "Revealed. Happy holidays!"
        if unreached:
            result += f" I couldn't post in {unreached} thread(s); the list in the announcements channel has everyone."
        return result

    def reset_question(self) -> str:
        return (f"This erases all {len(self.store.people())} sign-ups, matches and gifts, and forgets the channels. A "
                "backup is sent to you first. Forum threads and the prediction game are not touched.")

    async def do_reset(self) -> str:
        if not await self.backup("before reset"):
            return f"Nothing was erased, because the backup failed: {self.backup_error}"
        async with self.releasing:
            await self.close_hub("This Secret Santa has been closed.")
            self.store.reset()
            self.drafts.clear()
        return "Erased. Run `/santa-start` to begin again."

    # ---- commands ----------------------------------------------------------------------------------------------------------

    async def _confirmed(self, interaction: discord.Interaction, question: str, label: str) -> bool:
        view = ConfirmView(interaction.user.id, label)
        await reply(interaction, question, view=view)
        await view.wait()
        if view.timed_out:
            await interaction.edit_original_response(content="Timed out. Nothing changed.", view=None)
        return view.confirmed

    def _start_problem(self, announcements, forum, me) -> "str | None":
        """Why the event can't be started in, or moved to, these channels right now."""
        if self.store.phase() == db.REVEALED:
            return "The last event is finished. Open `/santa-admin` and press **Reset** first."
        for channel, needed in ((announcements, HUB_PERMS), (forum, FORUM_PERMS)):
            lacking = missing_permissions(channel, me, needed)
            if lacking:
                return f"I can't use {channel.mention}: I'm missing {', '.join(lacking)}. Nothing changed."
        if forum.flags.require_tag:
            return (f"{forum.mention} requires a tag on every post, and I don't add tags. Turn that setting off in the "
                    "forum's settings, then try again. Nothing changed.")
        current = self._channel("forum_id")
        if self.store.opened() and current is not None and current.id != forum.id:
            return (f"The watch threads are already open in {current.mention}, so the forum can't change now. Choose it "
                    "again (the announcements channel can still move), or reset to start over. Nothing changed.")
        return None

    @app_commands.command(name="santa-start", description="Secret Santa: choose the channels and post the hub")
    @app_commands.describe(announcements="Where the hub, the joining messages and notices go",
                           forum="The forum channel for the watch threads")
    async def start_event(self, interaction: discord.Interaction, announcements: discord.TextChannel,
                          forum: discord.ForumChannel):
        problem = self._start_problem(announcements, forum, interaction.guild.me)
        if problem:
            await reply(interaction, problem)
            return
        current = (self.store.get("hub_channel_id"), self.store.get("forum_id"))
        if self.store.people() and current != (str(announcements.id), str(forum.id)):
            question = (f"{len(self.store.people())} people are already signed up. Move the event to "
                        f"{announcements.mention} and {forum.mention}, keeping them? If those were test sign-ups, press "
                        "Cancel, then press **Reset** in `/santa-admin`.")
            if not await self._confirmed(interaction, question, "Move the event"):
                return
        else:
            await interaction.response.defer(ephemeral=True)
        async with self.releasing:                  # no threads can open while the channels change
            problem = self._start_problem(announcements, forum, interaction.guild.me)
            if problem:
                await reply(interaction, problem)
                return
            try:
                message = await announcements.send(
                    embed=santa_ui.hub_embed(self.store), view=santa_ui.HubView(self.store.phase())
                )
            except SEND_ERRORS:
                await reply(interaction, NOT_POSTED + " Nothing changed.")
                return
            await self.close_hub("This hub has moved. Use the newer one.")
            self.store.set("hub_channel_id", announcements.id)
            self.store.set("hub_message_id", message.id)
            self.store.set("forum_id", forum.id)
            await self.refresh_hub()                  # the first draft was written before these were saved
        try:
            await message.pin()
            pinned = "and pinned it"
        except SEND_ERRORS:
            pinned = "but couldn't pin it (pin it yourself)"
        await reply(interaction, f"Posted the hub in {announcements.mention} {pinned}. Joining messages and notices go "
                                 f"there, and watch threads go in {forum.mention}. Run `/santa-admin` to manage it.")

    @app_commands.command(name="santa-admin", description="Secret Santa: your command center")
    async def admin(self, interaction: discord.Interaction):
        await reply(interaction, **santa_admin.panel(self))

    @app_commands.command(name="santa-help", description="Secret Santa: how it works and what you can do")
    async def santa_help(self, interaction: discord.Interaction):
        await reply(interaction, embed=santa_ui.help_card(self.store, await self.bot.is_owner(interaction.user)))

    @app_commands.command(name="santa-status", description="Secret Santa: your own match, picks and thread (only you see it)")
    async def my_status(self, interaction: discord.Interaction):
        await reply(interaction, embed=santa_ui.status_card(self.store, interaction.user.id))

    @app_commands.command(name="santa-remove", description="Secret Santa: take someone out (only before the shuffle)")
    @app_commands.describe(member="Start typing the name of someone who signed up (even if they left the server)")
    async def remove(self, interaction: discord.Interaction, member: str):
        await reply(interaction, self.do_remove(member))

    @remove.autocomplete("member")
    async def _signed_up_names(self, interaction: discord.Interaction, typed: str):
        if not await self.bot.is_owner(interaction.user):        # suggestions skip the check the command itself gets
            return []
        needle = db.key(typed)
        matches = [p for p in self.store.people() if needle in db.key(p["name"])]
        return [app_commands.Choice(name=p["name"][:100], value=str(p["user_id"])) for p in matches[:25]]


async def setup(bot: commands.Bot):
    await bot.add_cog(Santa(bot))
