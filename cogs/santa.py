"""Secret Santa: the organiser's commands, the watch threads, direct messages and backups. Members use the hub and the
threads (santa_ui.py); the owner's command center is santa_admin.py.

Only the bot's owner can start an event, remove someone, restore a backup, step in for a quiet Santa or use the command
center; /santa-help and
/santa-status are for everyone. Nothing is posted in the forum unless the owner triggers it, now or at a time they set.
No channel post or answer to the owner shows who is gifting whom, or anyone's alias, before the reveal.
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

import santa_admin
import santa_db as db
import santa_ui
import style
from common import ConfirmView, missing_permissions, ranking, reply
from textutil import clip, esc

log = logging.getLogger("predictionbot")

BACKUP_EVERY = timedelta(hours=1)      # at most this often for ordinary changes; shuffle, posting and reveal send one at once
RETRY_AFTER = timedelta(minutes=10)    # for a set-time posting where nothing could be posted
SEND_ERRORS = (discord.HTTPException, aiohttp.ClientError, OSError)
HUB_PERMS = ("view_channel", "send_messages", "embed_links")
WELCOME_PERMS = ("view_channel", "send_messages")
FORUM_PERMS = ("view_channel", "send_messages", "send_messages_in_threads", "embed_links")
NOT_POSTED = "I couldn't post in the announcements channel; check that I can view it, send messages and embed links there."
START_FIRST = "Start the event first: `/santa-start` with the announcements channel, welcome channel and forum."
WRONG_STAGE = "Threads can only be posted after the shuffle and before the reveal."
STILL_SENDING = "Messages are still being sent. Wait for that to finish, then try again."
TIME_HELP = "Type a time in India time such as `20:00` or `24-12 20:00` (day-month)."
PINGS = discord.AllowedMentions(users=True, roles=False, everyone=False)
MEMBER_COMMANDS = {"santa-help", "santa-status"}      # everything else is the owner's
BACKUP_PREFIX = "santa-backup-"
MAX_BACKUP_BYTES = 8 * 1024 * 1024


def names(people: list) -> str:
    return clip(", ".join(esc(p["name"]) for p in people), 600)


def couldnt_dm(people: list) -> str:
    return f"\nCouldn't DM: {names(people)}." if people else ""


def gift_notice(item) -> str:
    """The DM a Santa gets when an anime for their match is posted. `item` is its roster() row, thread included."""
    name, thread = esc(item["recipient_name"]), f"<#{item['thread_id']}>"
    if item["by_host"]:
        return f"📮 The host stepped in and posted an anime for **{name}**: {thread}. You don't need to send one."
    return f"📮 Your gift is up in **{name}**'s thread: {thread}\n{santa_ui.LURK_WARNING}"


def reveal_entries(rows: list) -> list:
    """The master list, one block of text per Santa, then the leaderboard."""
    entries = []
    for r in rows:
        santa, recipient = esc(r["santa"]), esc(r["recipient"])
        entry = f"🎅 **{esc(r['alias'])}** was **{santa}** → gifted **{recipient}**"
        if r["state"] != "delivered":
            entry += "\nNo gift was posted."
        else:
            rating = f"⭐ {r['rating']}/{db.MAX_RATING}" if r["rating"] else "not rated"
            picked = "Host's pick: " if r["by_host"] else ""
            entry += f"\n{picked}{esc(r['anime'])} · {rating}"
        if r["santa_guess_name"] is not None:
            right = r["santa_guess_id"] == r["santa_id"]
            entry += f"\n{recipient} guessed {esc(r['santa_guess_name'])} {'✅' if right else '❌'}"
        entries.append(entry + "\n")
    names_by_id = {r["santa_id"]: esc(r["santa"]) for r in rows}
    entries.append("### 🏆 Leaderboard")
    entries += [f"{rank}. **{names_by_id[user_id]}** — {style.pts(total)}"
                for rank, user_id, total in ranking(db.points(rows))]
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
        self.told_of_failure = False         # the owner has heard that a set-time posting is failing

    async def cog_load(self):
        self.store = db.Store(os.path.join(os.environ.get("DATA_DIR", "data"), "santa.db"))
        self.bot.add_view(santa_ui.HubView())
        self.bot.add_view(santa_ui.DMView())
        self.bot.add_view(santa_admin.AdminView())
        self.bot.add_dynamic_items(santa_ui.RateButton, santa_ui.GuessButton, santa_ui.FirstVersionButton)
        self.clock.start()

    def cog_unload(self):
        self.clock.cancel()
        self.store.close()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Applies to every command here (not to the members' buttons)."""
        if interaction.command.name in MEMBER_COMMANDS or await self.bot.is_owner(interaction.user):
            return True
        raise app_commands.CheckFailure(santa_ui.signed("Only the bot's owner can use the Secret Santa commands."))

    # ---- the announcements and welcome channels -------------------------------------------------------------------------

    def _channel(self, setting: str):
        channel_id = self.store.get(setting)
        return self.bot.get_channel(int(channel_id)) if channel_id else None

    async def post(self, channel=None, **message) -> bool:
        """Posts in a channel (the announcements channel unless told otherwise). False if that didn't work."""
        channel = channel or self._channel("hub_channel_id")
        if channel is None:
            return False
        try:
            await channel.send(**message)
        except SEND_ERRORS as e:
            log.warning("Couldn't post a Secret Santa message: %s", e)
            return False
        return True

    async def welcome(self, user_id: int):
        """A random welcome that tags the person who just joined, and nobody else."""
        await self.post(
            self._channel("welcome_id"), content=santa_ui.welcome_text(user_id),
            allowed_mentions=discord.AllowedMentions(users=[discord.Object(user_id)], roles=False, everyone=False,
                                                     replied_user=False),
        )

    async def ping_everyone(self, text: str) -> bool:
        """The same notice to all participants. It never singles anyone out, so it can't give a match away."""
        batches = [[]]
        for person in self.store.people():
            if len(batches[-1]) == 70:        # 70 mentions, the notice and the contact line stay under 2000 characters
                batches.append([])
            batches[-1].append(f"<@{person['user_id']}>")
        sent = True
        for number, batch in enumerate(batches):
            content = (f"{text}\n" if number == 0 else "") + " ".join(batch)
            sent &= await self.post(content=santa_ui.signed(content), allowed_mentions=PINGS)
        return sent

    async def refresh_hub(self) -> bool:
        """Rewrites the hub message to match the current stage. False if it can't be reached."""
        channel, message_id = self._channel("hub_channel_id"), self.store.get("hub_message_id")
        if channel is None or not message_id:
            return False
        try:
            await channel.get_partial_message(int(message_id)).edit(
                embed=santa_ui.hub_embed(self.store), view=santa_ui.HubView(self.store.phase())
            )
        except SEND_ERRORS as e:
            log.warning("Couldn't update the Secret Santa hub: %s", e)
            return False
        return True

    async def close_hub(self, why: str, channel=None, message_id: str = None):
        """Takes the buttons off a hub message (the current one unless told otherwise)."""
        channel = channel or self._channel("hub_channel_id")
        message_id = message_id or self.store.get("hub_message_id")
        if channel is None or not message_id:
            return
        try:
            await channel.get_partial_message(int(message_id)).edit(
                embed=santa_ui.embed("🎅 Secret Santa Hub", why), view=None
            )
        except SEND_ERRORS as e:
            log.warning("Couldn't close the old Secret Santa hub: %s", e)

    # ---- direct messages -----------------------------------------------------------------------------------------------

    async def dm(self, user_id: int, text: str) -> bool:
        """Messages a member privately, with their card and the Send Gift button. Never raises; remembers who has DMs
        closed."""
        try:
            channel = await self.bot.create_dm(discord.Object(id=user_id))
            await channel.send(text, embed=santa_ui.dm_card(self.store, user_id), view=santa_ui.DMView())
        except SEND_ERRORS as e:
            log.warning("Couldn't DM a Secret Santa member: %s", e)
            if isinstance(e, discord.Forbidden):
                self.store.set_dm(user_id, False)
            return False
        self.store.set_dm(user_id, True)
        return True

    async def dm_each(self, messages: list) -> list:
        """Sends [(person, text)] and returns the people who couldn't be reached."""
        return [person for person, text in messages if not await self.dm(person["user_id"], text)]

    # ---- the watch threads ---------------------------------------------------------------------------------------------

    async def _thread(self, thread_id: int):
        return self.bot.get_channel(thread_id) or await self.bot.fetch_channel(thread_id)

    async def _deliver(self, forum: discord.ForumChannel, item):
        """Brings one person's thread up to date: makes it (the first time, or again if it was deleted) or posts a
        waiting gift into it. Returns (thread id, whether it was made, whether its name is right)."""
        recipient, thread = item["recipient_id"], None
        if item["thread_id"]:
            try:
                thread = await self._thread(item["thread_id"])
            except discord.NotFound:
                pass
        name = item["recipient_name"][:100]              # never an alias: that would name them as someone's Santa
        card, view = santa_ui.gift_card(item)
        message = {"embed": card, "allowed_mentions": PINGS, **({"view": view} if view else {})}
        if thread is None:
            made = await forum.create_thread(name=name, content=santa_ui.opening_text(recipient),
                                             auto_archive_duration=10080, **message)           # a week
            self.store.delivered(recipient, made.thread.id)
            return made.thread.id, True, True
        if item["state"] == "queued":
            await thread.send(santa_ui.gift_text(recipient, item["by_host"], item["reroll"]), **message)
            self.store.delivered(recipient, thread.id)
        if thread.name != name:                          # threads from the first version carried an alias in the name
            try:
                await thread.edit(name=name, archived=False)   # an archived thread only changes if this reopens it
            except SEND_ERRORS as e:
                log.warning("Couldn't rename a Secret Santa thread: %s", e)
                return thread.id, False, False
        return thread.id, False, True

    async def release(self, reason: str = "posting", set_time_at: datetime = None) -> str:
        """Gives everyone a thread, posts every waiting gift in it and tells each of those Santas by DM. Returns what
        happened, which also goes to the owner with the backup (the only way to hear about a posting made at a set time).
        Whatever fails stays waiting. With `set_time_at` (when the clock ran it), a run that gets nowhere sets the time
        again."""
        messages = []                                       # to the Santas, sent once gifts can be changed again
        async with self.releasing:
            if self.store.phase() != db.GIFTING:
                return WRONG_STAGE
            self.store.set("deliver_at", "")              # a posting uses up the set time
            roster = self.store.roster()
            waiting, posted, made, unrenamed, problem = len(self.store.ready()), 0, 0, 0, None
            first = not self.store.opened()
            forum = self._channel("forum_id")
            if not isinstance(forum, discord.ForumChannel):
                roster, problem = [], "I can't find the forum. Run `/santa-start` with it again."
            for item in roster:
                try:
                    thread_id, new, renamed = await self._deliver(forum, item)
                except SEND_ERRORS as e:
                    log.warning("Couldn't post a Secret Santa thread: %s", e)
                    problem = str(e)
                    continue
                made += new
                unrenamed += not renamed
                self.store.mark_open()
                if item["state"] == "queued":
                    posted += 1
                    messages.append((self.store.person(item["santa_id"]),
                                     gift_notice(dict(item, thread_id=thread_id))))
            if not (waiting or made or problem):
                result = "Nothing was waiting to be posted."
            else:
                result = f"Posted {posted} of {waiting} gifts. Opened {made} new thread(s)."
            if problem:
                result += f" Some are still waiting: {problem}"
            retry = set_time_at is not None and bool(problem) and not (posted or made)
            if retry:
                again = set_time_at + RETRY_AFTER
                self.store.set("deliver_at", again.isoformat())
                result += f"\nI'll try again {santa_ui.stamp(again)}. **Cancel Time** stops that."
            if unrenamed:
                result += (f"\n⚠️ Couldn't rename {unrenamed} old thread(s), so an alias still shows in the name. Check my "
                           "thread permissions, then **Post Now** again.")
            missing = self.store.missing()
            if missing:
                result += f"\nNo gift yet from: {names(missing)}."
            if first and made and not await self.ping_everyone(
                f"🎄 **The watch threads are live in <#{forum.id}>!** Find yours."
            ):
                result += f"\n{NOT_POSTED}"
        result += couldnt_dm(await self.dm_each(messages))
        await self.refresh_hub()
        if not (retry and self.told_of_failure):                # one notice per run of failures, not one per retry
            sent = await self.backup(f"{reason}: {result}")
            self.told_of_failure = retry and sent
        return clip(result, 1900)                         # Discord's message limit, whatever an error said

    def posting_question(self) -> str:
        unopened = sum(not row["thread_id"] for row in self.store.roster())
        question = (f"Post the {len(self.store.ready())} gift(s) waiting now and open threads for {unopened} people who "
                    "don't have one? It can't be undone.")
        missing = self.store.missing()
        if missing:
            question = (f"These Santas haven't sent a gift yet: {names(missing)}.\n{question} Their receivers get a "
                        "\"on its way\" post (or step in first with `/santa-gift`); gifts go in when you post again.")
        return question

    async def stand_in(self, recipient_id: int, anime: str, note: str) -> str:
        """The owner gives someone an anime because their Santa hasn't. Once the threads are open it goes into theirs at
        once; before that it waits for the posting like any gift."""
        async with self.releasing:
            problem = self.store.stand_in(recipient_id, anime, note)
            if problem:
                return problem
            item = self.store.incoming(recipient_id)
            name = esc(item["recipient_name"])
            if not self.store.opened():
                return f"Saved for **{name}**. It goes out with everyone's when you press **Post Now**."
            forum = self._channel("forum_id")
            if not isinstance(forum, discord.ForumChannel):
                return f"Saved for **{name}**, but I can't find the forum. Run `/santa-start`, then press **Post Now**."
            try:
                thread_id, _, _ = await self._deliver(forum, item)
            except SEND_ERRORS as e:
                log.warning("Couldn't post the owner's Secret Santa pick: %s", e)
                return clip(f"Saved for **{name}**, but I couldn't post it: {e}. Press **Post Now** to try again.", 1900)
        await self.dm(item["santa_id"], gift_notice(dict(item, thread_id=thread_id)))
        await self.backup("host stepped in")
        return f"Posted in **{name}**'s thread: <#{thread_id}>"

    async def ask_for_another(self, recipient_id: int) -> str:
        """The owner asks a Santa for a different anime, because their match has already seen this one."""
        problem = self.store.reroll(recipient_id)
        if problem:
            return problem
        item = self.store.incoming(recipient_id)
        name = esc(item["recipient_name"])
        reached = await self.dm(item["santa_id"],
                                f"🔁 **{name}** has already seen **{esc(item['anime'])}**. Please send them a different "
                                "anime as soon as you can: press **Send Gift** below.")
        await self.backup("reroll")
        if not reached:
            return (f"Couldn't DM **{name}**'s Santa (closed DMs?). **Submit Gift** on the hub works for them, or pick "
                    "one yourself with `/santa-gift`.")
        return f"Asked **{name}**'s Santa for a new anime. It goes into their thread as soon as they send it."

    async def post_replacement(self, recipient_id: int) -> "int | None":
        """Posts a rerolled gift without waiting for Post Now. Returns the thread id, or None if it is still waiting."""
        async with self.releasing:
            item, thread_id = self.store.incoming(recipient_id), None
            forum = self._channel("forum_id")
            if isinstance(forum, discord.ForumChannel):
                try:
                    thread_id, _, _ = await self._deliver(forum, item)
                except SEND_ERRORS as e:
                    log.warning("Couldn't post a rerolled Secret Santa gift: %s", e)
        name = item["recipient_name"]
        await self.backup(f"{name}'s new anime is in their thread" if thread_id
                          else f"couldn't post {name}'s new anime, press Post Now")
        return thread_id

    def uncovered_list(self) -> str:
        """Who still has no anime, for the owner. Receivers only: it never pairs them with a Santa."""
        if self.store.phase() != db.GIFTING:
            return "You can step in after the shuffle and before the reveal."
        listed = lambda rows, key, room: clip(", ".join(esc(r[key]) for r in rows), room)      # noqa: E731
        uncovered, ready = self.store.uncovered(), self.store.ready()
        text = (f"**No anime yet ({len(uncovered)}):** {listed(uncovered, 'name', 1000)}" if uncovered
                else "**Everyone has an anime** from their Santa or from you.")
        rerolling = self.store.rerolling()
        if rerolling:
            text += (f"\n**Already seen theirs, new one not sent ({len(rerolling)}):** "
                     f"{listed(rerolling, 'recipient_name', 600)}")
        if ready:
            text += f"\n**Sent, waiting for Post Now ({len(ready)}):** {listed(ready, 'recipient_name', 600)}"
        if uncovered:
            text += ("\n\nGive one with `/santa-gift member: anime:`. Choose only a member to see their anime list and "
                     "tastes.")
        return text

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
        self.told_of_failure = False                      # the owner's new choice: report its trouble afresh
        await self.refresh_hub()
        if moment is None:
            return "Cancelled: no posting time is set."
        result = f"Posting set for {santa_ui.stamp(moment)}. The hub shows it."
        missing = self.store.missing()
        if missing:
            result += f"\nNo gift yet from: {names(missing)}."
        return result

    async def tick(self, now: datetime):
        """Run every minute: posts when the set time has passed (also one missed while offline), and backs up."""
        due = self.store.get("deliver_at")
        if due and self.store.phase() == db.GIFTING and datetime.fromisoformat(due) <= now:
            await self.release("set-time posting", set_time_at=now)
        if self.store.dirty() and (self.last_backup is None or now - self.last_backup >= BACKUP_EVERY):
            await self.backup("hourly", now)

    @tasks.loop(minutes=1)
    async def clock(self):
        try:
            await self.tick(datetime.now(timezone.utc))
        except Exception:      # noqa: BLE001 - an error must not stop all future postings
            log.exception("The Secret Santa clock failed; it will try again in a minute")

    @clock.before_loop
    async def catch_up(self):
        """Before the first tick: once connected, rewrites the hub if the update changed the database."""
        await self.bot.wait_until_ready()
        if self.store.upgraded:
            await self.refresh_hub()

    # ---- backups ---------------------------------------------------------------------------------------------------------

    async def backup(self, reason: str, now: datetime = None) -> bool:
        """Sends the Secret Santa database to the bot's owner by DM, never to a channel: it contains every match."""
        now = now or datetime.now(timezone.utc)
        try:
            owner = await self._owner()
            await owner.send(
                clip(f"Secret Santa backup ({reason}). It contains every match.", 1900),
                file=discord.File(io.BytesIO(self.store.snapshot()), filename=f"{BACKUP_PREFIX}{now:%Y%m%d-%H%M%S}.db"),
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

    async def _owner(self):
        info = await self.bot.application_info()
        return info.team.owner if info.team else info.owner

    async def newest_backup(self):
        """(bytes, description) of the newest backup in the owner's DMs that has sign-ups in it, or None."""
        owner = await self._owner()
        channel = owner.dm_channel or await owner.create_dm()
        async for message in channel.history(limit=200):
            if message.author.id != self.bot.user.id:           # only files this bot sent are picked up by themselves
                continue
            for file in message.attachments:
                if not (file.filename.startswith(BACKUP_PREFIX) and file.size <= MAX_BACKUP_BYTES):
                    continue
                data = await file.read()
                try:
                    if db.inspect(data)["people"]:
                        return data, f"the backup of {santa_ui.stamp(message.created_at)}"
                except db.InvalidBackup as e:
                    log.warning("Skipped an unusable Secret Santa backup: %s", e)
        return None

    async def do_restore(self, data: bytes) -> str:
        """Replaces the event with a backup, after saving what is there now."""
        async with self.releasing:                              # never halfway through a posting
            if self.store.people() and not await self.backup("before restore"):
                return f"Nothing was changed, because saving the current event failed: {self.backup_error}"
            old = self._channel("hub_channel_id"), self.store.get("hub_message_id")
            try:
                self.store.restore(data)
            except db.InvalidBackup as e:
                return f"I can't use that file: {e}. Nothing was changed."
            timed = self.store.get("deliver_at")
            self.store.set("deliver_at", "")                    # an old posting time must not fire by surprise
            self.drafts.clear()
            if old[1] and old[1] != self.store.get("hub_message_id"):
                await self.close_hub("This hub has moved. Use the newer one.", *old)
            hub = await self.refresh_hub()
        await self.backup("after restore")
        result = f"Restored: {len(self.store.people())} sign-ups, stage **{self.store.phase()}**."
        if timed:
            result += " The saved posting time was cleared; set it again if you want one."
        if not hub:
            result += "\nI couldn't reach its hub message: run `/santa-start` to post a new one."
        return result + "\nAnything posted after that backup was made may be posted again."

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
            return ["**Not started.** Run `/santa-start` with the announcements channel, welcome channel and forum.", backup]
        people, unreachable = store.people(), store.unreachable()
        lines = [f"Stage: **{store.phase()}**", f"Signed up: **{len(people)}**"]
        if unreachable:
            lines.append(f"Can't DM: {names(unreachable)}")
        if store.phase() == db.GIFTING:
            roster, missing = store.roster(), store.missing()
            posted = [r for r in roster if r["state"] == "delivered" and not r["by_host"]]
            hosted = sum(bool(r["by_host"]) for r in roster)
            lines.append(f"Santas who have sent a gift: **{len(people) - len(missing) - hosted} of {len(people)}**")
            if hosted:
                lines.append(f"Picked by you: **{hosted}**")
            lines.append(f"Waiting to be posted: **{len(store.ready())}**")
            lines.append(f"Threads open: **{sum(bool(r['thread_id']) for r in roster)} of {len(roster)}**")
            lines.append(f"Rated: **{sum(bool(r['rating']) for r in posted)} of {len(posted)}** posted gifts")
            if missing:
                lines.append(f"No gift yet from: {names(missing)} (step in with `/santa-gift`)")
            lines.append(santa_ui.when_posted(store) if store.get("deliver_at") else "No posting time set.")
        welcome = store.get("welcome_id") or store.get("hub_channel_id")
        lines.append(f"Announcements: <#{store.get('hub_channel_id')}> · Welcome: <#{welcome}> · "
                     f"Forum: <#{store.get('forum_id')}>")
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
        notice = "🔀 Matches are out! Here is who you're gifting. Send them one anime with **Send Gift** below."
        unreached = await self.dm_each([(p, notice) for p in people])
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
        waiting = {}                                    # user id -> (person, what they still owe)
        for p in self.store.missing():
            name = esc(self.store.match(p["user_id"])["name"])
            waiting[p["user_id"]] = (p, [f"⏰ Reminder: your gift for **{name}** is still missing. Press **Send Gift** "
                                         "below."])
        for p in self.store.unrated():
            waiting.setdefault(p["user_id"], (p, []))[1].append(
                f"⏰ Reminder: you haven't rated your gift. Press **Rate** in <#{p['thread_id']}> once you've watched it."
            )
        if not waiting:
            return "Nobody needs a reminder."
        if self.nudging.locked():
            return STILL_SENDING
        async with self.nudging:
            unreached = await self.dm_each([(p, "\n".join(lines)) for p, lines in waiting.values()])
        return f"Reminded {len(waiting) - len(unreached)}." + couldnt_dm(unreached)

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
            unreached = await self.dm_each([(p, hello) for p in unconfirmed])
        return f"Checked {len(unconfirmed)}: reached {len(unconfirmed) - len(unreached)}." + couldnt_dm(unreached)

    def do_remove(self, user_id) -> str:
        person = self._signed_up(user_id)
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
                if await self.post(embed=page.set_footer(text=santa_ui.CONTACT)):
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
                text = f"🎉 <@{r['recipient_id']}>, **{esc(r['alias'])}**, your Secret Santa, was <@{r['santa_id']}>!"
                if r["santa_guess_name"] is not None:
                    text += (" You guessed right! ✅" if r["santa_guess_id"] == r["santa_id"]
                             else f" You guessed {esc(r['santa_guess_name'])} ❌")
                try:
                    only = discord.AllowedMentions(                 # an alias typed as a mention pings nobody
                        users=[discord.Object(r["recipient_id"]), discord.Object(r["santa_id"])],
                        roles=False, everyone=False, replied_user=False,
                    )
                    await (await self._thread(r["thread_id"])).send(santa_ui.signed(text), allowed_mentions=only)
                except SEND_ERRORS as e:
                    log.warning("Couldn't reveal in a thread: %s", e)
                    unreached += 1
            await self.backup("reveal")
        result = "Revealed. Happy holidays!"
        if unreached:
            result += f" I couldn't post in {unreached} thread(s); the list in the announcements channel has everyone."
        return result

    def reveal_question(self) -> str:
        question = ("This posts **every match** and the leaderboard in the announcements channel, tells the threads, and "
                    "ends the event. It can't be undone.")
        unrated, unposted = self.store.unrated(), len(self.store.ready())
        uncovered = len(self.store.uncovered())
        if uncovered:
            question += f"\nStill without an anime: {uncovered}. Cancel and use `/santa-gift` to give them one."
        if unrated:
            question += f"\nThese haven't rated their gift (their Santa scores nothing): {names(unrated)}."
        if unposted:
            question += f"\n{unposted} gift(s) haven't been posted."
        return question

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

    def _start_problem(self, announcements, welcome, forum, me) -> "str | None":
        """Why the event can't be started in, or moved to, these channels right now."""
        if self.store.phase() == db.REVEALED:
            return "The last event is finished. Open `/santa-admin` and press **Reset** first."
        for channel, needed in ((announcements, HUB_PERMS), (welcome, WELCOME_PERMS), (forum, FORUM_PERMS)):
            lacking = missing_permissions(channel, me, needed)
            if lacking:
                return f"I can't use {channel.mention}: I'm missing {', '.join(lacking)}. Nothing changed."
        if forum.flags.require_tag:
            return (f"{forum.mention} requires a tag on every post, and I don't add tags. Turn that setting off in the "
                    "forum's settings, then try again. Nothing changed.")
        current = self._channel("forum_id")
        if self.store.opened() and current is not None and current.id != forum.id:
            return (f"The watch threads are already open in {current.mention}, so the forum can't change now. Choose it "
                    "again (the other channels can still move), or reset to start over. Nothing changed.")
        return None

    @app_commands.command(name="santa-start", description="Secret Santa: choose the channels and post the hub")
    @app_commands.describe(announcements="Where the hub, notices and the reveal go",
                           welcome="Where each new sign-up is welcomed",
                           forum="The forum channel for the watch threads")
    async def start_event(self, interaction: discord.Interaction, announcements: discord.TextChannel,
                          welcome: discord.TextChannel, forum: discord.ForumChannel):
        me = interaction.guild.me
        problem = self._start_problem(announcements, welcome, forum, me)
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
            problem = self._start_problem(announcements, welcome, forum, me)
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
            self.store.set("welcome_id", welcome.id)
            self.store.set("forum_id", forum.id)
            await self.refresh_hub()                  # the first draft was written before these were saved
        try:
            await message.pin()
            pinned = "and pinned it"
        except SEND_ERRORS:
            pinned = "but couldn't pin it (pin it yourself)"
        await reply(interaction, f"Posted the hub in {announcements.mention} {pinned}. Welcomes go in {welcome.mention} "
                                 f"and watch threads in {forum.mention}. Run `/santa-admin` to manage it.")

    @app_commands.command(name="santa-restore", description="Secret Santa: bring the event back from a backup")
    @app_commands.describe(file="A santa-backup file. Leave empty for the newest one in my DMs to you with sign-ups")
    async def restore(self, interaction: discord.Interaction, file: discord.Attachment = None):
        await interaction.response.defer(ephemeral=True)
        try:
            if file is not None:
                if file.size > MAX_BACKUP_BYTES:
                    await reply(interaction, "That file is too large to be one of my backups.")
                    return
                data, source = await file.read(), f"your file `{file.filename}`"
            else:
                found = await self.newest_backup()
                if found is None:
                    await reply(interaction, "I found no Secret Santa backup with sign-ups in our DMs. Attach one to "
                                             "the command instead.")
                    return
                data, source = found
            info = db.inspect(data)
        except db.InvalidBackup as e:
            await reply(interaction, f"I can't use that file: {e}.")
            return
        except discord.HTTPException as e:
            await reply(interaction, f"I couldn't fetch the backup ({e.status}). Try again in a minute.")
            return
        question = (f"Restore {source}? It holds {info['people']} sign-ups, stage **{info['phase']}**. It **replaces** "
                    f"the current event ({len(self.store.people())} sign-ups), which is backed up to you first.")
        if await self._confirmed(interaction, question, "Restore this backup"):
            await interaction.edit_original_response(content=await self.do_restore(data), view=None)

    @app_commands.command(name="santa-admin", description="Secret Santa: your command center")
    async def admin(self, interaction: discord.Interaction):
        await reply(interaction, **santa_admin.panel(self))

    @app_commands.command(name="santa-gift", description="Secret Santa: see who has no anime, and step in for their Santa")
    @app_commands.describe(member="Who it's for. Leave everything empty to see who still has none",
                           anime="The anime you're giving them. Leave empty to see their list and tastes",
                           note="A note shown with it (optional)")
    async def stand_in_command(self, interaction: discord.Interaction, member: str = None,
                               anime: app_commands.Range[str, 1, 100] = None,
                               note: app_commands.Range[str, 0, 500] = ""):
        if self.store.phase() != db.GIFTING or (member is None and anime is None):
            await reply(interaction, self.uncovered_list())
            return
        if member is None:
            await reply(interaction, "Choose who it's for in `member`.")
            return
        person = self._signed_up(member)
        if person is None:
            await reply(interaction, "Choose a suggestion for someone who is signed up.")
        elif anime is None:
            await reply(interaction, embed=santa_ui.taste_card(person))
        else:
            await interaction.response.defer(ephemeral=True)          # posting can take a moment
            await reply(interaction, await self.stand_in(person["user_id"], anime, note))

    @stand_in_command.autocomplete("member")
    async def _without_a_santa_gift(self, interaction: discord.Interaction, typed: str):
        if self.store.phase() != db.GIFTING:
            return []
        waiting_hosted = [self.store.person(r["recipient_id"]) for r in self.store.ready() if r["by_host"]]
        seen = [self.store.person(r["recipient_id"]) for r in self.store.rerolling()]
        return await self._suggest(interaction, typed, self.store.uncovered() + waiting_hosted + seen)

    @app_commands.command(name="santa-reroll", description="Secret Santa: they've seen their anime, ask their Santa for another")
    @app_commands.describe(member="Who has already seen theirs")
    async def reroll_command(self, interaction: discord.Interaction, member: str):
        person = self._signed_up(member)
        if person is None:
            await reply(interaction, "Choose a suggestion for someone who is signed up.")
            return
        await interaction.response.defer(ephemeral=True)          # the DM can take a moment
        await reply(interaction, await self.ask_for_another(person["user_id"]))

    @reroll_command.autocomplete("member")
    async def _with_a_posted_gift(self, interaction: discord.Interaction, typed: str):
        if self.store.phase() != db.GIFTING:
            return []
        posted = [self.store.person(r["recipient_id"]) for r in self.store.roster() if r["state"] == "delivered"]
        return await self._suggest(interaction, typed, posted)

    @app_commands.command(name="santa-help", description="Secret Santa: how it works and what you can do")
    async def santa_help(self, interaction: discord.Interaction):
        await reply(interaction, embed=santa_ui.help_card(self.store, await self.bot.is_owner(interaction.user)))

    @app_commands.command(name="santa-status", description="Secret Santa: your own match, gift and thread (only you see it)")
    async def my_status(self, interaction: discord.Interaction):
        await reply(interaction, embed=santa_ui.status_card(self.store, interaction.user.id))

    @app_commands.command(name="santa-remove", description="Secret Santa: take someone out (only before the shuffle)")
    @app_commands.describe(member="Start typing the name of someone who signed up (even if they left the server)")
    async def remove(self, interaction: discord.Interaction, member: str):
        await reply(interaction, self.do_remove(member))

    @remove.autocomplete("member")
    async def _signed_up_names(self, interaction: discord.Interaction, typed: str):
        return await self._suggest(interaction, typed, self.store.people())

    async def _suggest(self, interaction: discord.Interaction, typed: str, people: list) -> list:
        if not await self.bot.is_owner(interaction.user):        # suggestions skip the check the command itself gets
            return []
        needle = db.key(typed)
        matches = [p for p in people if needle in db.key(p["name"])]
        return [app_commands.Choice(name=p["name"][:100], value=str(p["user_id"])) for p in matches[:25]]

    def _signed_up(self, user_id: str):
        """The sign-up for a suggestion's value, or None for anything typed by hand."""
        return next((p for p in self.store.people() if str(p["user_id"]) == str(user_id)), None)


async def setup(bot: commands.Bot):
    await bot.add_cog(Santa(bot))
