"""Один проход синхронизации: файл -> проверки -> WB -> отчёт."""
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from . import stockfile
from .alert import Alerter
from .config import Config
from .wbclient import WBClient, WBError

log = logging.getLogger("wb.sync")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class Syncer:
    def __init__(self, cfg: Config, client: WBClient, clock=time.time, sleep=time.sleep,
                 alerter: Alerter | None = None):
        self.cfg = cfg
        self.alerter = alerter or Alerter()
        self.client = client
        self.clock = clock
        self.sleep = sleep
        self._map: dict[str, int] = {}
        self._map_at = 0.0
        self.status_path = cfg.state_dir / "last_run.json"

    def _barcodes(self) -> dict[str, int]:
        if not self._map or self.clock() - self._map_at > self.cfg.cards_refresh_sec:
            self._map = self.client.barcode_map()
            self._map_at = self.clock()
            log.info("Карточки WB загружены: %d баркодов", len(self._map))
        return self._map

    def run_once(self) -> dict:
        report = {"started_at": now_iso(), "file": str(self.cfg.csv_path), "result": None,
                  "in_file": 0, "sent": 0, "updated": 0, "failed": [], "rejected": [],
                  "unknown_barcodes": [], "message": ""}
        try:
            self._run(report)
        except WBError as e:
            report["result"] = "error"
            report["message"] = f"WB: {e}"
            log.error("Проход прерван: %s", e)
        except Exception as e:  # чтобы цикл не падал целиком
            report["result"] = "error"
            report["message"] = f"{type(e).__name__}: {e}"
            log.exception("Проход прерван")
        report["finished_at"] = now_iso()
        # файла нет / он старый / WB недоступен — остатки не менялись, нужен человек
        report["needs_human"] = report["result"] in ("skipped", "error")
        self.alerter.update(report["message"] if report["needs_human"] else None)
        self._save(report)
        return report

    def _run(self, report: dict) -> None:
        path: Path = self.cfg.csv_path
        if not path.exists():
            report["result"] = "skipped"
            report["message"] = "Файла выгрузки нет — остатки на WB не менялись, проверьте выгрузку склада"
            log.warning(report["message"])
            return
        age = self.clock() - path.stat().st_mtime
        report["file_age_sec"] = int(age)
        if age > self.cfg.stale_after_sec:
            report["result"] = "skipped"
            report["message"] = (f"Файл не обновлялся {int(age // 60)} мин — остатки на WB не менялись, "
                                 "проверьте выгрузку склада")
            log.warning(report["message"])
            return

        if age < 2:
            self.sleep(2)  # файл могли ещё не дописать
        parsed = stockfile.parse(path)
        report["in_file"] = len(parsed.stocks) + len(parsed.rejected)
        report["rejected"] = parsed.rejected

        mapping = self._barcodes()
        items, unknown = [], []
        for bc, qty in parsed.stocks.items():
            chrt = mapping.get(bc)
            if chrt is None:
                unknown.append(bc)
            else:
                items.append({"chrtId": chrt, "amount": qty, "_barcode": bc})
        report["unknown_barcodes"] = unknown

        for i in range(0, len(items), self.cfg.batch_size):
            batch = items[i:i + self.cfg.batch_size]
            ok, err = self._send_batch(batch)
            report["sent"] += len(batch)
            if ok:
                report["updated"] += len(batch)
            else:
                report["failed"].extend({"barcode": it["_barcode"], "error": err} for it in batch)

        report["result"] = "ok" if not report["failed"] else "partial"
        report["message"] = (f"Обновлено {report['updated']} из {len(items)}; "
                             f"отклонено строк файла: {len(parsed.rejected)}; "
                             f"нет на WB: {len(unknown)}")
        log.info(report["message"])

    def _send_batch(self, batch: list[dict]) -> tuple[bool, str]:
        payload = [{"chrtId": it["chrtId"], "amount": it["amount"]} for it in batch]
        err = ""
        for attempt in range(1, self.cfg.max_retries + 1):
            status, text = self.client.set_stocks(self.cfg.warehouse_id, payload)
            if status in (200, 204):
                return True, ""
            err = f"HTTP {status}: {text[:300]}"
            if 400 <= status < 500 and status != 429:
                return False, err  # повтор не поможет, ошибка в данных
            self.sleep(min(2 ** attempt, 30))
        return False, err

    def _save(self, report: dict) -> None:
        self.status_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.status_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.status_path)
