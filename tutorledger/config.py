"""Налаштування з оточення (.env підхоплюється автоматично)."""
from __future__ import annotations

import os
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
    demo: bool = False  # лише для `tutorledger demo`: без Google, тестові дані
    contact_email: str = ""  # для сторінки /privacy (можна не вказувати)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "tutorledger.sqlite3"

    @property
    def redirect_uri(self) -> str:
        return self.base_url.rstrip("/") + "/auth/callback"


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
    )
