"""Клиент API Wildberries: запросы, лимиты, лог запросов без секретов."""
import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger("wb.http")

SECRET_HEADERS = {"authorization"}


class WBError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


def _mask(headers: dict) -> dict:
    return {k: ("***" if k.lower() in SECRET_HEADERS else v) for k, v in headers.items()}


class WBClient:
    def __init__(self, token: str, content_url: str, marketplace_url: str,
                 timeout: int = 30, max_429_waits: int = 5, sleep=time.sleep):
        self.token = token
        self.content_url = content_url
        self.marketplace_url = marketplace_url
        self.timeout = timeout
        self.max_429_waits = max_429_waits
        self.sleep = sleep

    # --- низкий уровень -------------------------------------------------
    def request(self, method: str, url: str, body=None) -> tuple[int, str]:
        headers = {"Authorization": self.token, "Content-Type": "application/json"}
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        for attempt in range(self.max_429_waits + 1):
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            log.info("-> %s %s headers=%s body=%s", method, url, _mask(headers),
                     data.decode() if data else "")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    status, text, rh = r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
            except urllib.error.HTTPError as e:
                status, text, rh = e.code, e.read().decode("utf-8", "replace"), dict(e.headers)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                # сеть недоступна: отдаём как 503, чтобы сработал обычный повтор с паузой
                log.warning("<- сеть: %s %s", url, e)
                return 503, f"network error: {e}"
            log.info("<- %s %s headers=%s body=%s", status, url, rh, text)
            if status != 429:
                self._pace(rh)
                return status, text
            # WB банит за повторные 429, поэтому ждём столько, сколько просит сервер
            wait = _retry_after(rh)
            log.warning("429 от WB, жду %.1f c (попытка %d)", wait, attempt + 1)
            self.sleep(wait)
        return status, text

    def _pace(self, headers: dict) -> None:
        """Лимит исчерпан — ждём сброса заранее, а не ловим 429 (за повторные 429 WB банит)."""
        h = {k.lower(): v for k, v in headers.items()}
        if h.get("x-ratelimit-remaining") == "0":
            wait = _retry_after(headers, default=2.0)
            log.info("Лимит запросов исчерпан, пауза %.1f c", wait)
            self.sleep(wait)

    # --- методы ---------------------------------------------------------
    def warehouses(self) -> list[dict]:
        status, text = self.request("GET", f"{self.marketplace_url}/api/v3/warehouses")
        if status != 200:
            raise WBError(status, text)
        return json.loads(text)

    def barcode_map(self) -> dict[str, int]:
        """Баркод -> chrtID по всем карточкам продавца (постранично, курсором)."""
        result: dict[str, int] = {}
        cursor = {"limit": 100}
        while True:
            body = {"settings": {"cursor": cursor, "filter": {"withPhoto": -1}}}
            status, text = self.request("POST", f"{self.content_url}/content/v2/get/cards/list", body)
            if status != 200:
                raise WBError(status, text)
            data = json.loads(text)
            for card in data.get("cards", []):
                for size in card.get("sizes", []):
                    for sku in size.get("skus", []):
                        result[sku] = size["chrtID"]
            c = data.get("cursor", {})
            if c.get("total", 0) < cursor["limit"]:
                return result
            cursor = {"limit": 100, "updatedAt": c["updatedAt"], "nmID": c["nmID"]}

    def set_stocks(self, warehouse_id: int, items: list[dict]) -> tuple[int, str]:
        """items: [{"chrtId": int, "amount": int}], до 1000 штук."""
        return self.request("PUT", f"{self.marketplace_url}/api/v3/stocks/{warehouse_id}",
                            {"stocks": items})


def _retry_after(headers: dict, default: float = 10.0) -> float:
    h = {k.lower(): v for k, v in headers.items()}
    for key in ("x-ratelimit-retry", "retry-after", "x-ratelimit-reset"):
        try:
            v = float(h[key])
            if v > 0:
                return min(v, 120)
        except (KeyError, ValueError):
            pass
    return default
