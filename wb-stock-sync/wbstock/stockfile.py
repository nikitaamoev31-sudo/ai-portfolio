"""Чтение выгрузки склада. Битые строки не угадываем, а откладываем в отчёт."""
import re
from dataclasses import dataclass, field
from pathlib import Path

BARCODE_RE = re.compile(r"^\d{6,20}$")


@dataclass
class ParseResult:
    stocks: dict[str, int] = field(default_factory=dict)
    rejected: list[dict] = field(default_factory=list)  # {"line", "raw", "reason"}


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251")  # выгрузки 1С/складских программ часто в Windows-1251


def _delimiter(text: str) -> str:
    first = next((l for l in text.splitlines() if l.strip()), "")
    for d in (";", "\t", ","):
        if d in first:
            return d
    return ";"


def parse(path: Path) -> ParseResult:
    text = _decode(path.read_bytes())
    delim = _delimiter(text)
    res = ParseResult()
    seen: dict[str, int] = {}
    conflicts: set[str] = set()

    for n, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(delim)]
        if n == 1 and not parts[0].isdigit():
            continue  # заголовок
        if len(parts) != 2:
            res.rejected.append({"line": n, "raw": raw, "reason": "ожидалось 2 колонки"})
            continue
        barcode, qty = parts
        if not BARCODE_RE.match(barcode):
            res.rejected.append({"line": n, "raw": raw, "reason": "некорректный баркод"})
            continue
        if not qty.isdigit():
            reason = "пустой остаток" if qty == "" else (
                "отрицательный остаток" if re.fullmatch(r"-\d+", qty) else "остаток не целое число")
            res.rejected.append({"line": n, "raw": raw, "reason": reason})
            continue
        value = int(qty)
        if barcode in seen and seen[barcode] != value:
            conflicts.add(barcode)
        seen[barcode] = value

    for bc in conflicts:
        seen.pop(bc)
        res.rejected.append({"line": None, "raw": bc, "reason": "баркод повторяется с разными остатками"})
    res.stocks = seen
    return res
