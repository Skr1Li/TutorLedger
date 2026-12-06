"""Settings from the environment (.env is picked up automatically)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")

DEFAULT_RATE_IND = 250.0
DEFAULT_RATE_GRP = 150.0


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass
class Settings:
    base_url: str
    google_client_id: str
    google_client_secret: str
    secret_key: str
    admin_emails: set[str] = field(default_factory=set)
    data_dir: Path = Path("data")
    demo: bool = False  # only for `tutorledger demo`: no Google, test data
    contact_email: str = ""  # for the /privacy page (optional)
    night_off: str = ""  # "01:00-07:00": the server is off for the night (deploy/night-off.*), pages say so

    @property
    def db_path(self) -> Path:
        return self.data_dir / "tutorledger.sqlite3"

    @property
    def redirect_uri(self) -> str:
        return self.base_url.rstrip("/") + "/auth/callback"


def _night_off(raw: str) -> str:
    """«01:00-07:00» or nothing (a wrong value is ignored, not fatal)."""
    raw = raw.replace(" ", "")
    return raw if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d", raw) else ""


def load_settings() -> Settings:
    _load_dotenv(Path(os.environ.get("TUTORLEDGER_ENV", ".env")))
    data_dir = Path(os.environ.get("DATA_DIR", "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        base_url=os.environ.get("BASE_URL", "http://localhost:8000"),
        google_client_id=os.environ.get("GOOGLE_CLIENT_ID", ""),
        google_client_secret=os.environ.get("GOOGLE_CLIENT_SECRET", ""),
        secret_key=os.environ.get("SECRET_KEY", ""),
        admin_emails={
            e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "").split(",") if e.strip()
        },
        data_dir=data_dir,
        contact_email=os.environ.get("CONTACT_EMAIL", "").strip(),
        night_off=_night_off(os.environ.get("NIGHT_OFF", "")),
    )
