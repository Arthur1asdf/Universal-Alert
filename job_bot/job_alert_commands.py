from __future__ import annotations

import logging

import discord
from discord import app_commands

from job_bot.models import AppConfig


TRACK_LABELS = {"internship": "Internship", "new_grad": "New-grad"}


def register_job_alert_command(
    tree: app_commands.CommandTree,
    *,
    config: AppConfig,
) -> None:
    logger = logging.getLogger("job_alert_commands")

    @tree.command(
        name="job-alert",
        description="Opt in or out of the configured internship or new-grad digest alert.",
    )
    @app_commands.guild_only()
    @app_commands.describe(track="Which job digest alert should be toggled?")
    @app_commands.choices(
        track=[
            app_commands.Choice(name="Internships", value="internship"),
            app_commands.Choice(name="New grad", value="new_grad"),
        ]
    )
    async def job_alert(
        interaction: discord.Interaction,
        track: app_commands.Choice[str],
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "This command must be used in a server.", ephemeral=True
            )
            return
        role_id = config.alert_role_id_for_track(track.value)
        role = guild.get_role(role_id) if role_id is not None else None
        if role is None:
            await interaction.response.send_message(
                f"No opt-in {TRACK_LABELS[track.value].lower()} alert role is configured yet.",
                ephemeral=True,
            )
            return
        if role.is_default() or role.managed:
            await interaction.response.send_message(
                "That alert role cannot be assigned by the bot. Ask an administrator to configure another role.",
                ephemeral=True,
            )
            return
        bot_member = guild.me
        if bot_member is None and interaction.client.user is not None:
            bot_member = await guild.fetch_member(interaction.client.user.id)
        if bot_member is None or not bot_member.guild_permissions.manage_roles:
            await interaction.response.send_message(
                "I need the Manage Roles permission to manage alert subscriptions.",
                ephemeral=True,
            )
            return
        if role >= bot_member.top_role:
            await interaction.response.send_message(
                "Move my bot role above the alert role, then try again.", ephemeral=True
            )
            return
        member = interaction.user
        if not isinstance(member, discord.Member):
            member = await guild.fetch_member(interaction.user.id)
        try:
            if role in member.roles:
                await member.remove_roles(role, reason="Job alert opt-out")
                message = f"You will no longer receive {TRACK_LABELS[track.value].lower()} digest pings."
                action = "opt_out"
            else:
                await member.add_roles(role, reason="Job alert opt-in")
                message = f"You will receive {TRACK_LABELS[track.value].lower()} digest pings."
                action = "opt_in"
        except discord.Forbidden:
            logger.exception("job_alert_role_change_failed user=%s role=%s", member.id, role.id)
            await interaction.response.send_message(
                "Discord blocked that role change. Check my role position and permissions.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(message, ephemeral=True)
        logger.info(
            "job_alert_subscription track=%s action=%s user=%s role=%s",
            track.value,
            action,
            interaction.user.id,
            role.id,
        )
