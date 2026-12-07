"""Настройки сервиса: читаются из переменных окружения и файла .env."""
import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: str = ".env") -> None:
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass
class Config:
    token: str
    content_url: str
    marketplace_url: str
    common_url: str
    exchange_dir: Path
    csv_name: str
    warehouse_id: int | None
    interval_sec: int
    stale_after_sec: int
    batch_size: int
    max_retries: int
    state_dir: Path
    web_host: str
    web_port: int
    cards_refresh_sec: int

    @property
    def csv_path(self) -> Path:
        return self.exchange_dir / self.csv_name


def from_env() -> Config:
    load_dotenv()
    token = os.environ.get("WB_TOKEN", "").strip()
    if not token:
        raise SystemExit("Не задан WB_TOKEN (см. .env.example)")
    wh = os.environ.get("WB_WAREHOUSE_ID", "").strip()
    return Config(
        token=token,
        content_url=os.environ.get("WB_CONTENT_URL", "https://content-api.wildberries.ru").rstrip("/"),
        marketplace_url=os.environ.get("WB_MARKETPLACE_URL", "https://marketplace-api.wildberries.ru").rstrip("/"),
        common_url=os.environ.get("WB_COMMON_URL", "https://common-api.wildberries.ru").rstrip("/"),
        exchange_dir=Path(os.environ.get("EXCHANGE_DIR", "./exchange")),
        csv_name=os.environ.get("CSV_NAME", "stocks.csv"),
        warehouse_id=int(wh) if wh else None,
        interval_sec=int(os.environ.get("INTERVAL_SEC", "60")),
        stale_after_sec=int(os.environ.get("STALE_AFTER_SEC", "3600")),
        batch_size=min(int(os.environ.get("BATCH_SIZE", "1000")), 1000),
        max_retries=int(os.environ.get("MAX_RETRIES", "3")),
        state_dir=Path(os.environ.get("STATE_DIR", "./state")),
        web_host=os.environ.get("WEB_HOST", "127.0.0.1"),
        web_port=int(os.environ.get("WEB_PORT", "8080")),
        cards_refresh_sec=int(os.environ.get("CARDS_REFRESH_SEC", "3600")),
    )
