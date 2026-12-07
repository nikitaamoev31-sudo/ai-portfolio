"""Позвать человека: лог уровня ERROR, баннер на странице статуса и, если настроено, Telegram.
Шлём один раз при появлении проблемы и один раз, когда она ушла, а не каждую минуту."""
import json
import logging
import os
import urllib.parse
import urllib.request

log = logging.getLogger("wb.alert")


class Alerter:
    def __init__(self, tg_token: str = "", tg_chat_id: str = ""):
        self.tg_token = tg_token
        self.tg_chat_id = tg_chat_id
        self.active: str | None = None

    @classmethod
    def from_env(cls) -> "Alerter":
        return cls(os.environ.get("ALERT_TG_BOT_TOKEN", ""), os.environ.get("ALERT_TG_CHAT_ID", ""))

    def update(self, problem: str | None) -> None:
        if problem and problem != self.active:
            log.error("НУЖЕН ЧЕЛОВЕК: %s", problem)
            self._send(f"⚠️ Остатки WB: {problem}")
        elif not problem and self.active:
            log.warning("Проблема ушла: %s", self.active)
            self._send("✅ Остатки WB: синхронизация снова работает")
        self.active = problem

    def _send(self, text: str) -> None:
        if not (self.tg_token and self.tg_chat_id):
            return
        data = urllib.parse.urlencode({"chat_id": self.tg_chat_id, "text": text}).encode()
        try:
            urllib.request.urlopen(
                f"https://api.telegram.org/bot{self.tg_token}/sendMessage", data=data, timeout=10)
        except Exception as e:  # оповещение не должно ронять сервис
            log.warning("Не удалось отправить оповещение в Telegram: %s", e)
