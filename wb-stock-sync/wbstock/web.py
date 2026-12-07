"""Страница статуса последнего прохода."""
import html
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LABELS = {"ok": "Успешно", "partial": "Частично", "skipped": "Пропущен", "error": "Ошибка", None: "—"}


def render(report: dict | None) -> str:
    if not report:
        body = "<p>Проходов ещё не было.</p>"
    else:
        e = html.escape
        rows = "".join(f"<tr><td>{e(str(f['barcode']))}</td><td>{e(f['error'])}</td></tr>"
                       for f in report.get("failed", []))
        rej = "".join(f"<tr><td>{r['line'] or ''}</td><td>{e(r['raw'])}</td><td>{e(r['reason'])}</td></tr>"
                      for r in report.get("rejected", []))
        unk = ", ".join(e(b) for b in report.get("unknown_barcodes", []))
        banner = ""
        if report.get("needs_human"):
            banner = (f'<div style="background:#fde2e1;border:2px solid #d93025;padding:12px;margin:12px 0">'
                      f'<b>Нужен человек:</b> {e(report.get("message", ""))}</div>')
        body = f"""{banner}
<p><b>Последний проход:</b> {e(report.get('finished_at', ''))} —
<b>{LABELS.get(report.get('result'), report.get('result'))}</b></p>
<p>{e(report.get('message', ''))}</p>
<p>Строк в файле: {report.get('in_file', 0)} · отправлено: {report.get('sent', 0)} ·
обновлено: {report.get('updated', 0)}</p>
<h3>Не прошло в WB ({len(report.get('failed', []))})</h3>
<table><tr><th>Баркод</th><th>Ошибка</th></tr>{rows}</table>
<h3>Отклонено из файла ({len(report.get('rejected', []))})</h3>
<table><tr><th>Строка</th><th>Значение</th><th>Причина</th></tr>{rej}</table>
<h3>Нет в карточках WB ({len(report.get('unknown_barcodes', []))})</h3><p>{unk or '—'}</p>"""
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="30"><title>Остатки WB</title>
<style>body{{font-family:system-ui,sans-serif;max-width:900px;margin:24px auto;padding:0 16px}}
table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ddd;padding:4px 8px;text-align:left}}</style>
</head><body><h1>Синхронизация остатков WB</h1>{body}</body></html>"""


def serve(status_path: Path, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            report = None
            if status_path.exists():
                report = json.loads(status_path.read_text(encoding="utf-8"))
            if self.path.startswith("/api/status"):
                data, ctype = json.dumps(report, ensure_ascii=False).encode(), "application/json"
            else:
                data, ctype = render(report).encode(), "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
