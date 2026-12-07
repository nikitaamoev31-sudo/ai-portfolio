import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from wbstock import stockfile
from wbstock.config import Config
from wbstock.sync import Syncer
from wbstock.wbclient import WBClient, _mask

SAMPLE = Path(__file__).parent / "sample_stocks.csv"


class FakeWB:
    """Мини-WB: карточки, склады, остатки. Можно заставить вернуть 429/500."""

    def __init__(self, barcodes: dict[str, int]):
        self.barcodes = barcodes  # barcode -> chrtID
        self.stocks: dict[int, int] = {}
        self.put_calls = 0
        self.fail_next: list[int] = []
        self.auth_seen: list[str] = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def _send(self, code, obj=None, headers=None):
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if obj is not None:
                    self.wfile.write(json.dumps(obj).encode())

            def _body(self):
                n = int(self.headers.get("Content-Length", 0))
                return json.loads(self.rfile.read(n) or b"{}")

            def do_GET(self):
                fake.auth_seen.append(self.headers.get("Authorization"))
                if self.path == "/api/v3/warehouses":
                    return self._send(200, [{"id": 1, "name": "Основной"}, {"id": 2, "name": "Второй"}])
                self._send(404, {})

            def do_POST(self):
                body = self._body()
                if self.path == "/content/v2/get/cards/list":
                    items = sorted(fake.barcodes.items())
                    start = body["settings"]["cursor"].get("nmID", 0)
                    page = items[start:start + 100]
                    cards = [{"nmID": i, "sizes": [{"chrtID": c, "skus": [b]}]} for i, (b, c) in
                             enumerate(page, start=start)]
                    return self._send(200, {"cards": cards, "cursor": {
                        "updatedAt": "x", "nmID": start + len(page), "total": len(page)}})
                self._send(404, {})

            def do_PUT(self):
                body = self._body()
                fake.put_calls += 1
                if fake.fail_next:
                    code = fake.fail_next.pop(0)
                    return self._send(code, {"error": "fail"}, {"X-Ratelimit-Retry": "0.01"})
                for s in body["stocks"]:
                    fake.stocks[s["chrtId"]] = s["amount"]
                self._send(204)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def make_cfg(tmp: Path, url: str, **kw) -> Config:
    base = dict(token="SECRET", content_url=url, marketplace_url=url, common_url=url,
                exchange_dir=tmp, csv_name="stocks.csv", warehouse_id=1, interval_sec=60,
                stale_after_sec=3600, batch_size=1000, max_retries=3, state_dir=tmp / "state",
                web_host="127.0.0.1", web_port=0, cards_refresh_sec=3600)
    base.update(kw)
    return Config(**base)


class ParseTest(unittest.TestCase):
    def test_sample_file(self):
        r = stockfile.parse(SAMPLE)
        reasons = sorted(x["reason"] for x in r.rejected)
        self.assertIn("пустой остаток", reasons)
        self.assertIn("отрицательный остаток", reasons)
        self.assertIn("остаток не целое число", reasons)
        self.assertGreater(len(r.stocks), 2900)
        for v in r.stocks.values():
            self.assertGreaterEqual(v, 0)


    def test_cp1251_and_tab(self):
        tmp = Path(tempfile.mkdtemp()) / "s.csv"
        tmp.write_bytes("баркод\tостаток\r\n2034680823053\t5\r\n".encode("cp1251"))
        self.assertEqual(stockfile.parse(tmp).stocks, {"2034680823053": 5})


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.parsed = stockfile.parse(SAMPLE)
        bcs = list(self.parsed.stocks)
        self.fake = FakeWB({b: 1000 + i for i, b in enumerate(bcs[:-5])})  # 5 баркодов нет на WB
        self.batches = -(-(len(bcs) - 5) // 1000)
        (self.tmp / "stocks.csv").write_bytes(SAMPLE.read_bytes())

    def tearDown(self):
        self.fake.close()

    def syncer(self, **kw):
        cfg = make_cfg(self.tmp, self.fake.url, **kw)
        client = WBClient("SECRET", self.fake.url, self.fake.url, sleep=lambda s: None)
        return Syncer(cfg, client, sleep=lambda s: None)

    def test_full_pass(self):
        rep = self.syncer().run_once()
        self.assertEqual(rep["result"], "ok")
        self.assertEqual(rep["updated"], len(self.parsed.stocks) - 5)
        self.assertEqual(len(rep["unknown_barcodes"]), 5)
        self.assertEqual(self.fake.put_calls, self.batches)  # пачки по 1000, а не 3000 запросов
        self.assertTrue((self.tmp / "state" / "last_run.json").exists())

    def test_stale_file_does_not_touch_wb(self):
        old = time.time() - 2 * 3600
        os.utime(self.tmp / "stocks.csv", (old, old))
        rep = self.syncer().run_once()
        self.assertEqual(rep["result"], "skipped")
        self.assertEqual(self.fake.put_calls, 0)

    def test_missing_file_does_not_touch_wb(self):
        (self.tmp / "stocks.csv").unlink()
        rep = self.syncer().run_once()
        self.assertEqual(rep["result"], "skipped")
        self.assertTrue(rep["needs_human"])
        self.assertEqual(self.fake.put_calls, 0)

    def test_alert_sent_once_and_cleared(self):
        sent = []
        from wbstock.alert import Alerter
        a = Alerter()
        a._send = sent.append
        s = self.syncer()
        s.alerter = a
        (self.tmp / "stocks.csv").rename(self.tmp / "x.csv")
        s.run_once(); s.run_once()
        self.assertEqual(len(sent), 1)
        (self.tmp / "x.csv").rename(self.tmp / "stocks.csv")
        rep = s.run_once()
        self.assertFalse(rep["needs_human"])
        self.assertEqual(len(sent), 2)

    def test_retry_only_failed_batch(self):
        self.fake.fail_next = [500]
        rep = self.syncer().run_once()
        self.assertEqual(rep["result"], "ok")
        self.assertEqual(self.fake.put_calls, self.batches + 1)  # повтор одной пачки, не всего файла

    def test_429_waits_and_retries(self):
        self.fake.fail_next = [429]
        rep = self.syncer().run_once()
        self.assertEqual(rep["result"], "ok")

    def test_bad_request_not_retried(self):
        self.fake.fail_next = [400]
        rep = self.syncer().run_once()
        self.assertEqual(rep["result"], "partial")
        self.assertEqual(len(rep["failed"]), 1000)
        self.assertEqual(self.fake.put_calls, self.batches)

    def test_gives_up_after_max_retries(self):
        self.fake.fail_next = [500, 500, 500]
        rep = self.syncer(max_retries=3).run_once()
        self.assertEqual(rep["result"], "partial")


class NetworkTest(unittest.TestCase):
    def test_network_error_is_retryable(self):
        c = WBClient("T", "http://127.0.0.1:1", "http://127.0.0.1:1", timeout=1)
        status, _ = c.set_stocks(1, [])
        self.assertEqual(status, 503)


class LogTest(unittest.TestCase):
    def test_token_masked(self):
        self.assertEqual(_mask({"Authorization": "SECRET", "X": "1"}), {"Authorization": "***", "X": "1"})


if __name__ == "__main__":
    unittest.main()
