"""Запуск: python -m wbstock [--once]"""
import argparse
import logging
import logging.handlers
import sys
import time
from pathlib import Path

from .config import from_env
from .alert import Alerter
from .sync import Syncer
from .wbclient import WBClient, WBError
from .web import serve


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.addFilter(lambda r: r.name != "wb.http" or r.levelno >= logging.WARNING)
    http_file = logging.handlers.RotatingFileHandler(
        log_dir / "requests.log", maxBytes=20_000_000, backupCount=5, encoding="utf-8")
    http_file.setFormatter(fmt)
    app_file = logging.handlers.RotatingFileHandler(
        log_dir / "service.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    app_file.setFormatter(fmt)
    app_file.addFilter(lambda r: r.name != "wb.http" or r.levelno >= logging.WARNING)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (console, http_file, app_file):
        root.addHandler(h)


def check_warehouse(cfg, client) -> None:
    try:
        whs = client.warehouses()
    except WBError as e:
        print(f"WB недоступен: {e}", file=sys.stderr)
        sys.exit(2)
    ids = {w["id"]: w["name"] for w in whs}
    if cfg.warehouse_id is None:
        print("\nНе выбран склад продавца. Склады в кабинете:", file=sys.stderr)
        for wid, name in ids.items():
            print(f"  {wid}  {name}", file=sys.stderr)
        print("\nУкажите нужный в .env: WB_WAREHOUSE_ID=<id> и запустите снова.", file=sys.stderr)
        sys.exit(2)
    if cfg.warehouse_id not in ids:
        sys.exit(f"Склада {cfg.warehouse_id} нет в кабинете. Доступны: {ids}")
    logging.getLogger("wb").info("Склад: %s (%s)", cfg.warehouse_id, ids[cfg.warehouse_id])


def main() -> None:
    ap = argparse.ArgumentParser(description="Синхронизация остатков склада с Wildberries")
    ap.add_argument("--once", action="store_true", help="один проход и выход")
    args = ap.parse_args()

    cfg = from_env()
    setup_logging(cfg.state_dir / "logs")
    client = WBClient(cfg.token, cfg.content_url, cfg.marketplace_url)
    check_warehouse(cfg, client)
    syncer = Syncer(cfg, client, alerter=Alerter.from_env())

    if args.once:
        report = syncer.run_once()
        print(report["message"])
        sys.exit(0 if report["result"] in ("ok", "partial") else 1)

    serve(syncer.status_path, cfg.web_host, cfg.web_port)
    logging.getLogger("wb").info("Статус: http://%s:%d", cfg.web_host, cfg.web_port)
    while True:
        started = time.monotonic()
        syncer.run_once()
        time.sleep(max(0.0, cfg.interval_sec - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
