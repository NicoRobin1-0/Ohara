"""
config.py - every setting for Boss1kBot lives here.

Values come from environment variables, optionally loaded from a local `.env`
file (tiny built-in loader, so no python-dotenv dependency is needed).
"""
import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv(path: Path) -> None:
    """Minimal .env parser: KEY=VALUE per line, '#' comments, optional quotes."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _float_or_none(name: str, default: str) -> float | None:
    raw = os.getenv(name, default).strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


@dataclass(frozen=True)
class Config:
    # --- Telegram -----------------------------------------------------------
    BOT_TOKEN: str
    ADMIN_ID: int

    # --- Storage ------------------------------------------------------------
    DB_PATH: str

    # --- Plans & quotas -----------------------------------------------------
    FREE_DAILY_IMAGES: int        # Free users: images per rolling 24h window
    PREMIUM_DAILY_IMAGES: int     # Premium users: 0 = unlimited
    PREMIUM_DAYS: int             # How long one approved payment lasts
    PREMIUM_PRICE_TEXT: str       # Shown to users, e.g. "5 USD / 30 days"
    PAYMENT_DETAILS: str          # Shown when user taps "Transfer"

    # --- LLM (any OpenAI-compatible chat/completions endpoint) ----------------
    LLM_API_KEY: str
    LLM_BASE_URL: str
    LLM_MODEL: str
    LLM_TEMPERATURE: float | None
    LLM_TIMEOUT: float            # seconds per attempt
    LLM_MAX_RETRIES: int

    # --- Conversation memory (keeps Termux RAM and DB small) ----------------
    HISTORY_MAX_MESSAGES: int     # messages sent to the LLM each turn
    HISTORY_MAX_CHARS: int        # character budget for that history
    DB_KEEP_MESSAGES: int         # rows kept per user in SQLite

    # --- Media providers ----------------------------------------------------
    IMAGE_PROVIDER: str           # "pollinations" | "openai" | "none"
    IMAGE_API_KEY: str
    IMAGE_BASE_URL: str
    IMAGE_MODEL: str
    VIDEO_PROVIDER: str           # "none" | "custom"
    VIDEO_API_KEY: str
    VIDEO_BASE_URL: str
    VIDEO_MODEL: str
    MEDIA_TIMEOUT: float


def load_config() -> Config:
    _load_dotenv(BASE_DIR / ".env")

    token = os.getenv("BOT_TOKEN", "").strip()
    admin_id = _int("ADMIN_ID", 0)
    if not token or admin_id <= 0:
        raise SystemExit(
            "Missing BOT_TOKEN or ADMIN_ID. Copy .env.example to .env and fill them in."
        )

    return Config(
        BOT_TOKEN=token,
        ADMIN_ID=admin_id,
        DB_PATH=os.getenv("DB_PATH", str(BASE_DIR / "boss1k.db")),
        FREE_DAILY_IMAGES=_int("FREE_DAILY_IMAGES", 5),
        PREMIUM_DAILY_IMAGES=_int("PREMIUM_DAILY_IMAGES", 0),
        PREMIUM_DAYS=_int("PREMIUM_DAYS", 30),
        PREMIUM_PRICE_TEXT=os.getenv("PREMIUM_PRICE_TEXT", "5 USD / 30 days"),
        PAYMENT_DETAILS=os.getenv(
            "PAYMENT_DETAILS",
            "Bank: YOUR BANK\\nAccount name: YOUR NAME\\nAccount no.: 0000 0000 0000",
        ).replace("\\n", "\n"),
        LLM_API_KEY=os.getenv("LLM_API_KEY", "").strip(),
        LLM_BASE_URL=os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        LLM_MODEL=os.getenv("LLM_MODEL", "gpt-4o-mini"),
        LLM_TEMPERATURE=_float_or_none("LLM_TEMPERATURE", "0.8"),
        LLM_TIMEOUT=float(_int("LLM_TIMEOUT", 45)),
        LLM_MAX_RETRIES=max(1, _int("LLM_MAX_RETRIES", 3)),
        HISTORY_MAX_MESSAGES=_int("HISTORY_MAX_MESSAGES", 16),
        HISTORY_MAX_CHARS=_int("HISTORY_MAX_CHARS", 6000),
        DB_KEEP_MESSAGES=_int("DB_KEEP_MESSAGES", 40),
        IMAGE_PROVIDER=os.getenv("IMAGE_PROVIDER", "pollinations").lower(),
        IMAGE_API_KEY=os.getenv("IMAGE_API_KEY", "").strip(),
        IMAGE_BASE_URL=os.getenv("IMAGE_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        IMAGE_MODEL=os.getenv("IMAGE_MODEL", "gpt-image-1"),
        VIDEO_PROVIDER=os.getenv("VIDEO_PROVIDER", "none").lower(),
        VIDEO_API_KEY=os.getenv("VIDEO_API_KEY", "").strip(),
        VIDEO_BASE_URL=os.getenv("VIDEO_BASE_URL", "").rstrip("/"),
        VIDEO_MODEL=os.getenv("VIDEO_MODEL", ""),
        MEDIA_TIMEOUT=float(_int("MEDIA_TIMEOUT", 120)),
    )
