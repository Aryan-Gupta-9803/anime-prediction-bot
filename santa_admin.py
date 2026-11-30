"""The owner's Secret Santa command center: one private panel with the status and a button for every action.

The buttons have fixed ids, so a panel keeps working after a restart. The panel changes to ask "are you sure?" before
anything that can't be undone. Greying a button out is only cosmetic: every action checks the stage again.
"""
import logging

import discord

import santa_db as db
import style
from common import ConfirmView, SafeModal, reply
from santa_ui import santa
from textutil import clip

log = logging.getLogger("predictionbot")

PREFIX = "santa:admin:"
STAGE_BUTTONS = {
    db.SIGNUP: {"refresh", "shuffle", "dms", "reset", "remove"},
    db.GIFTING: {"refresh", "post", "time", "cancel", "remind", "dms", "reveal", "reset"},
    db.REVEALED: {"refresh", "dms", "reset"},
}
NOT_OWNER = "Only the bot's owner can use the command center."


def panel(cog, note: str = None) -> dict:
    """The panel as send/edit arguments. `note` is what the last action did."""
    return {
        "content": clip(note, 1900) if note else None,
        "embed": style.embed("🎛️ Santa Command Center", (None, cog.status_lines())),
        "view": AdminView(cog.store),
    }


async def _run(interaction: discord.Interaction, action):
    """Does something that takes a moment, with the buttons away so it can't be started twice, then shows what happened."""
    await interaction.response.edit_message(content="Working...", embed=None, view=None)
    note = await action()
    await interaction.edit_original_response(**panel(santa(interaction), note))


async def _confirm_then(interaction: discord.Interaction, question: str, label: str, action):
    """Asks on the panel itself, then brings the panel back with the outcome."""
    view = ConfirmView(interaction.user.id, label)
    await interaction.response.edit_message(content=clip(question, 1900), embed=None, view=view)
    await view.wait()
    if view.confirmed:
        note = await action()
    else:
        note = "Timed out. Nothing changed." if view.timed_out else "Cancelled. Nothing changed."
    await interaction.edit_original_response(**panel(santa(interaction), note))


async def _show(interaction: discord.Interaction, note: str = None):
    await interaction.response.edit_message(**panel(santa(interaction), note))


class TimeForm(SafeModal, title="Set the posting time"):
    def __init__(self):
        super().__init__()
        self.when = discord.ui.TextInput(placeholder="20:00", max_length=20)
        self.add_item(discord.ui.Label(text="India time: 20:00 or 24-12 20:00", component=self.when))

    async def on_submit(self, interaction: discord.Interaction):
        await _run(interaction, lambda: santa(interaction).set_time(self.when.value))


class AdminView(discord.ui.View):
    def __init__(self, store=None):
        super().__init__(timeout=None)
        if store:
            allowed = STAGE_BUTTONS[store.phase()] if store.get("hub_channel_id") else {"refresh"}
            for item in self.children:
                item.disabled = item.custom_id.removeprefix(PREFIX) not in allowed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if await interaction.client.is_owner(interaction.user):
            return True
        await reply(interaction, NOT_OWNER)
        return False

    async def on_error(self, interaction, error, item):
        log.error("Secret Santa command center failed", exc_info=error)
        await reply(interaction, "Something went wrong, and it may not have gone through. Check the console.")

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary, custom_id=PREFIX + "refresh", row=0)
    async def press_refresh(self, interaction: discord.Interaction, button):
        await _show(interaction)

    @discord.ui.button(label="Shuffle", emoji="🔀", style=discord.ButtonStyle.primary, custom_id=PREFIX + "shuffle", row=0)
    async def press_shuffle(self, interaction: discord.Interaction, button):
        cog = santa(interaction)
        problem = cog.store.shuffle_problem()
        if problem:
            await _show(interaction, problem)
            return
        question = (f"Shuffle {len(cog.store.people())} people? Sign-ups close for good, and everyone is pinged and "
                    "DMed their match.")
        await _confirm_then(interaction, question, "Shuffle now", cog.do_shuffle)

    @discord.ui.button(label="Post Now", emoji="📮", style=discord.ButtonStyle.success, custom_id=PREFIX + "post", row=0)
    async def press_post(self, interaction: discord.Interaction, button):
        cog = santa(interaction)
        if cog.store.phase() != db.GIFTING or not cog.store.ready():
            await _show(interaction, cog.nothing_to_post())
            return
        await _confirm_then(interaction, cog.posting_question(), "Post now", cog.release)

    @discord.ui.button(label="Set Time", emoji="⏰", style=discord.ButtonStyle.secondary, custom_id=PREFIX + "time", row=0)
    async def press_time(self, interaction: discord.Interaction, button):
        await interaction.response.send_modal(TimeForm())

    @discord.ui.button(label="Cancel Time", emoji="✖️", style=discord.ButtonStyle.secondary, custom_id=PREFIX + "cancel", row=0)
    async def press_cancel(self, interaction: discord.Interaction, button):
        await _run(interaction, lambda: santa(interaction).set_time("cancel"))

    @discord.ui.button(label="Remind", emoji="🔔", style=discord.ButtonStyle.secondary, custom_id=PREFIX + "remind", row=1)
    async def press_remind(self, interaction: discord.Interaction, button):
        await _run(interaction, santa(interaction).do_remind)

    @discord.ui.button(label="Check DMs", emoji="✉️", style=discord.ButtonStyle.secondary, custom_id=PREFIX + "dms", row=1)
    async def press_dms(self, interaction: discord.Interaction, button):
        await _run(interaction, santa(interaction).do_check_dms)

    @discord.ui.button(label="Reveal", emoji="🎉", style=discord.ButtonStyle.primary, custom_id=PREFIX + "reveal", row=1)
    async def press_reveal(self, interaction: discord.Interaction, button):
        cog = santa(interaction)
        if cog.store.phase() != db.GIFTING:
            await _show(interaction, "There's nothing to reveal.")
            return
        await _confirm_then(interaction, "This posts **every match** in the announcements channel and the threads, and "
                                         "ends the event. It can't be undone.", "Reveal everything", cog.do_reveal)

    @discord.ui.button(label="Reset", emoji="🗑️", style=discord.ButtonStyle.danger, custom_id=PREFIX + "reset", row=1)
    async def press_reset(self, interaction: discord.Interaction, button):
        cog = santa(interaction)
        await _confirm_then(interaction, cog.reset_question(), "Erase the event", cog.do_reset)

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Remove a member (left the server? use /santa-remove)",
                       custom_id=PREFIX + "remove", row=2)
    async def pick_remove(self, interaction: discord.Interaction, menu):
        await _show(interaction, santa(interaction).do_remove(menu.values[0].id))
