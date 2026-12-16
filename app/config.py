"""Runtime configuration and credential detection for CallDesk."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "calldesk.db"
STATIC_DIR = BASE_DIR / "static"


def mask_phone(phone: str | None) -> str:
    """Return a privacy-safe phone representation keeping at most the last 4 digits."""
    if not phone:
        return "****"
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    if len(digits) <= 4:
        return "***" if digits else "****"
    return f"***{digits[-4:]}"


@dataclass(frozen=True)
class AppConfig:
    """Immutable snapshot of environment-driven runtime settings."""

    db_path: str
    twilio_account_sid: str
    twilio_auth_token: str
    twilio_phone_number: str
    llm_provider: str
    llm_api_key: str
    llm_model: str
    public_base_url: str

    @property
    def twilio_configured(self) -> bool:
        """True only when all required Twilio credentials are non-empty."""
        return bool(
            self.twilio_account_sid
            and self.twilio_auth_token
            and self.twilio_phone_number
        )

    @property
    def mode(self) -> str:
        """Return 'twilio' when Twilio credentials exist, else 'local'."""
        return "twilio" if self.twilio_configured else "local"

    @property
    def llm_configured(self) -> bool:
        """True when an LLM provider and API key are both configured."""
        return bool(self.llm_provider and self.llm_api_key)

    @property
    def brain_mode(self) -> str:
        """Return 'llm' when LLM is configured, else 'rules'."""
        return "llm" if self.llm_configured else "rules"


def load_config() -> AppConfig:
    """Load configuration from environment variables with safe local defaults."""
    db_path = os.environ.get("CALLDESK_DB_PATH", str(DEFAULT_DB_PATH))
    return AppConfig(
        db_path=db_path,
        twilio_account_sid=os.environ.get("TWILIO_ACCOUNT_SID", "").strip(),
        twilio_auth_token=os.environ.get("TWILIO_AUTH_TOKEN", "").strip(),
        twilio_phone_number=os.environ.get("TWILIO_PHONE_NUMBER", "").strip(),
        llm_provider=os.environ.get("LLM_PROVIDER", "").strip().lower(),
        llm_api_key=os.environ.get("LLM_API_KEY", "").strip(),
        llm_model=os.environ.get("LLM_MODEL", "").strip(),
        public_base_url=os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/"),
    )


def configure_logging() -> logging.Logger:
    """Configure application logger with clean formatting."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    return logging.getLogger("calldesk")
