"""Settings loaded from .env (never commit .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    # Fallback chain: free tier is ~20 requests/day per model, so we rotate when one runs out.
    gemini_models: tuple[str, ...] = tuple(m.strip() for m in os.getenv(
        "GEMINI_MODELS", "gemini-3.5-flash,gemini-3-flash-preview,gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m.strip())
    rcon_host: str = os.getenv("RCON_HOST", "127.0.0.1")
    rcon_port: int = int(os.getenv("RCON_PORT", "25576"))
    rcon_password: str = os.getenv("RCON_PASSWORD", "")
    discord_token: str = os.getenv("DISCORD_TOKEN", "")
    discord_admin_channel_id: str = os.getenv("DISCORD_ADMIN_CHANNEL_ID", "")
    discord_announce_channel_id: str = os.getenv("DISCORD_ANNOUNCE_CHANNEL_ID", "")
    discord_admin_role_id: str = os.getenv("DISCORD_ADMIN_ROLE_ID", "")

    # Control limits (spec §5.3)
    max_steward_steps: int = 15
    max_llm_calls_per_task: int = 25
    tool_retries: int = 2
    max_plan_revisions: int = 2

    skills_dir: Path = ROOT / "skills"
    soul_path: Path = ROOT / "SOUL.md"
    db_path: Path = ROOT / "data" / "agent.db"
    quota_path: Path = ROOT / "data" / "quota.json"


SETTINGS = Settings()
