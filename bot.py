from __future__ import annotations

import logging
import os

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

from serverscope import AuditEngine, AuditReport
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


def _serialize_report(report: AuditReport) -> dict:
    return {
        "guild_id": str(report.guild_id),
        "guild_name": report.guild_name,
        "score": report.score,
        "scoring_version": report.scoring_version,
        "collection_complete": report.collection_complete,
        "collection_notes": list(report.collection_notes),
        "scanned_roles": report.scanned_roles,
        "scanned_channels": report.scanned_channels,
        "skipped_channels": report.skipped_channels,
        "channel_coverage_percent": report.channel_coverage_percent,
        "counts": report.counts,
        "findings": [
            {
                "rule_id": item.rule_id,
                "title": item.title,
                "description": item.description,
                "recommendation": item.recommendation,
                "severity": item.severity.value,
                "resource_type": item.resource_type,
                "resource_id": item.resource_id,
                "resource_name": item.resource_name,
                "evidence": item.evidence,
            }
            for item in report.findings
        ],
    }


def _dashboard_url() -> str:
    return os.getenv("SERVERSCOPE_WEB_URL", "https://serverscope.onrender.com").rstrip("/")


def _dashboard_embed() -> discord.Embed:
    embed = discord.Embed(
        title="ServerScope · 대시보드 검사",
        description=(
            "서버 검사는 ServerScope 대시보드에서 진행하실 수 있습니다.\n"
            "대시보드에서 서버를 등록한 뒤 요금제에 포함된 검사 횟수로 검사를 실행해 주세요."
        ),
        color=discord.Color.blurple(),
        url=_dashboard_url(),
    )
    embed.set_footer(text="ServerScope · 검사 기록과 이용 횟수는 대시보드에서 확인하실 수 있습니다.")
    return embed


def _dashboard_view() -> discord.ui.View:
    view = discord.ui.View()
    view.add_item(discord.ui.Button(
        label="대시보드에서 검사하기",
        style=discord.ButtonStyle.link,
        url=_dashboard_url(),
        emoji="↗",
    ))
    return view

async def _complete_worker_job(
    session: aiohttp.ClientSession,
    base_url: str,
    headers: dict[str, str],
    job_id: str,
    payload: dict,
) -> None:
    async with session.post(
        f"{base_url}/internal/worker/jobs/{job_id}/complete",
        json=payload,
        headers=headers,
    ) as response:
        if response.status >= 300:
            detail = (await response.text())[:300]
            log.error("검사 작업 결과 전송 실패: HTTP %s · %s", response.status, detail)


async def _process_worker_job(
    session: aiohttp.ClientSession,
    base_url: str,
    headers: dict[str, str],
    job: dict,
) -> None:
    job_id = str(job.get("id", ""))
    guild_id = str(job.get("guild_id", ""))
    try:
        if not job_id or not guild_id.isdigit():
            raise ValueError("검사 작업 정보가 올바르지 않습니다.")
        guild = bot.get_guild(int(guild_id))
        if guild is None:
            raise RuntimeError("봇이 해당 서버에 연결되어 있지 않습니다.")

        bot_member = guild.get_member(bot.user.id) if bot.user else None
        if bot_member is None and bot.user is not None:
            bot_member = await guild.fetch_member(bot.user.id)
        if bot_member is None:
            raise RuntimeError("봇의 서버 멤버 정보를 확인할 수 없습니다.")

        snapshot = build_snapshot(guild, bot_member)
        report = engine.run(snapshot)
        await _complete_worker_job(
            session, base_url, headers, job_id, {"report": _serialize_report(report)}
        )
        log.info("웹사이트 검사 작업 완료: 서버=%s 작업=%s", guild_id, job_id)
    except Exception as exc:
        log.exception("웹사이트 검사 작업 실패: 서버=%s 작업=%s", guild_id, job_id)
        await _complete_worker_job(
            session, base_url, headers, job_id, {"error": str(exc)[:450] or "검사에 실패했습니다."}
        )


@tasks.loop(seconds=4)
async def poll_server_jobs() -> None:
    secret = os.getenv("BOT_API_SECRET", "").strip()
    if not secret:
        return

    base_url = os.getenv("SERVERSCOPE_API_URL", "https://serverscope.onrender.com").rstrip("/")
    headers = {"Authorization": f"Bearer {secret}"}
    timeout = aiohttp.ClientTimeout(total=20)
    guilds = [{"id": str(guild.id), "name": guild.name} for guild in bot.guilds]

    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                f"{base_url}/internal/worker/poll",
                json={"guilds": guilds},
                headers=headers,
            ) as response:
                if response.status != 200:
                    detail = (await response.text())[:300]
                    log.warning("웹 작업 서버 연결 실패: HTTP %s · %s", response.status, detail)
                    return
                data = await response.json()
            job = data.get("job") if isinstance(data, dict) else None
            if job:
                await _process_worker_job(session, base_url, headers, job)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        log.warning("웹 작업 서버에 연결하지 못했습니다.", exc_info=True)


@poll_server_jobs.before_loop
async def before_poll_server_jobs() -> None:
    await bot.wait_until_ready()


@bot.event
async def on_ready() -> None:
    try:
        synced = await bot.tree.sync()
        log.info("%s 로그인 완료 · 슬래시 명령어 %d개 동기화 완료", bot.user, len(synced))
    except discord.HTTPException:
        log.exception("슬래시 명령어 동기화에 실패했습니다.")

    if not poll_server_jobs.is_running():
        poll_server_jobs.start()
    if not os.getenv("BOT_API_SECRET", "").strip():
        log.warning("BOT_API_SECRET이 없어 웹사이트 검사 작업 연결을 시작하지 못했습니다.")


@bot.tree.command(
    name="서버검사",
    description="ServerScope 대시보드에서 서버 검사를 시작합니다.",
)
@app_commands.guild_only()
@app_commands.checks.has_permissions(manage_guild=True)
async def serverscope_audit(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(
        embed=_dashboard_embed(),
        view=_dashboard_view(),
        ephemeral=True,
    )


@serverscope_audit.error
async def serverscope_audit_error(
    interaction: discord.Interaction, error: app_commands.AppCommandError
) -> None:
    if isinstance(error, app_commands.MissingPermissions):
        message = "이 명령어는 서버 관리 권한이 있는 분만 사용할 수 있습니다."
    elif isinstance(error, app_commands.NoPrivateMessage):
        message = "디스코드 서버 안에서만 사용할 수 있습니다."
    else:
        log.error("명령어 처리 오류: %s", error)
        message = "명령어를 처리하는 중 오류가 발생했습니다."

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
