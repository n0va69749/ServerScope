from __future__ import annotations

import logging
import os

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from serverscope import AuditEngine, AuditReport, Severity
from serverscope.discord_adapter import build_snapshot

# Load local/CoreLab .env values without overriding variables already supplied
# by the hosting platform.
load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("serverscope")

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)
engine = AuditEngine()


def _make_report_embed(report: AuditReport) -> discord.Embed:
    if report.score is None:
        score_text = "산출하지 않음 (검사 범위 일부 누락)"
    else:
        score_text = f"{report.score}/100"

    embed = discord.Embed(
        title=f"서버스코프 검사 결과 · {report.guild_name}",
        description=(
            f"**설정 상태 점수:** {score_text}\n"
            f"**검사 역할:** {report.scanned_roles}개 · "
            f"**검사 채널:** {report.scanned_channels}개 · "
            f"**제외 채널:** {report.skipped_channels}개"
        ),
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="발견 항목",
        value=(
            f"🔴 치명적 {report.counts.get('critical', 0)} · "
            f"🟠 높음 {report.counts.get('high', 0)} · "
            f"🟡 보통 {report.counts.get('medium', 0)}\n"
            f"🔵 낮음 {report.counts.get('low', 0)} · "
            f"⚪ 정보 {report.counts.get('info', 0)}"
        ),
        inline=False,
    )

    for finding in report.findings[:8]:
        prefix = {
            Severity.CRITICAL: "🔴",
            Severity.HIGH: "🟠",
            Severity.MEDIUM: "🟡",
            Severity.LOW: "🔵",
            Severity.INFO: "⚪",
        }[finding.severity]
        detail = f"{finding.description}\n**권장 조치:** {finding.recommendation}"
        if len(detail) > 950:
            detail = detail[:947] + "..."
        embed.add_field(name=f"{prefix} {finding.title}"[:256], value=detail, inline=False)

    remaining = len(report.findings) - min(len(report.findings), 8)
    if remaining > 0:
        embed.add_field(name="추가 항목", value=f"그 외 {remaining}개 항목은 이 메시지에 표시되지 않았어.", inline=False)

    if not report.collection_complete:
        notes = "\n".join(f"• {note}" for note in report.collection_notes[:3])
        embed.add_field(
            name="검사 범위 주의",
            value=("일부 채널을 확인하지 못했어. 이 결과는 전체 서버 검사로 간주하면 안 돼.\n" + notes)[:1024],
            inline=False,
        )

    embed.set_footer(text="ServerScope · 설정 점수는 보안 보증이 아닌 참고용 지표야.")
    return embed


@bot.event
async def on_ready() -> None:
    try:
        synced = await bot.tree.sync()
        log.info("%s 로그인 완료 · 슬래시 명령어 %d개 동기화 완료", bot.user, len(synced))
    except discord.HTTPException:
        log.exception("슬래시 명령어 동기화에 실패했습니다.")


@bot.tree.command(
    name="serverscope-audit",
    description="현재 서버의 역할 및 채널 권한 설정을 검사합니다.",
    name_localizations={discord.Locale.korean: "서버검사"},
)
@app_commands.guild_only()
@app_commands.checks.has_permissions(manage_guild=True)
async def serverscope_audit(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)

    guild = interaction.guild
    if guild is None or bot.user is None:
        await interaction.followup.send("이 명령어는 디스코드 디스코드 서버 안에서만 사용할 수 있어.", ephemeral=True)
        return

    bot_member = guild.get_member(bot.user.id)
    if bot_member is None:
        try:
            bot_member = await guild.fetch_member(bot.user.id)
        except discord.HTTPException:
            await interaction.followup.send(
                "봇의 서버 멤버 정보를 가져오지 못했어. 잠시 후 다시 시도해 줘.",
                ephemeral=True,
            )
            return

    try:
        snapshot = build_snapshot(guild, bot_member)
        report = engine.run(snapshot)
        await interaction.followup.send(embed=_make_report_embed(report), ephemeral=True)
    except Exception:
        log.exception("서버 검사에 실패했습니다. 서버 ID=%s", guild.id)
        await interaction.followup.send(
            "검사 중 오류가 발생했어. 서버 관리자에게 로그 확인을 요청해 줘.",
            ephemeral=True,
        )


@serverscope_audit.error
async def serverscope_audit_error(
    interaction: discord.Interaction, error: app_commands.AppCommandError
) -> None:
    if isinstance(error, app_commands.MissingPermissions):
        message = "이 명령어는 서버 관리 권한이 있는 사람만 사용할 수 있어."
    elif isinstance(error, app_commands.NoPrivateMessage):
        message = "디스코드 서버 안에서만 사용할 수 있어."
    else:
        log.error("명령어 처리 오류: %s", error)
        message = "명령어를 처리하는 중 오류가 발생했어."

    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


def main() -> None:
    token = os.getenv("DISCORD_TOKEN") or os.getenv("DISCORD_BOT_TOKEN")
    if not token:
        raise RuntimeError(
            "DISCORD_TOKEN 또는 DISCORD_BOT_TOKEN 환경 변수가 설정되지 않았어. "
            "CoreLab 환경 변수 또는 .env 파일을 확인해 줘."
        )
    bot.run(token)


if __name__ == "__main__":
    main()
