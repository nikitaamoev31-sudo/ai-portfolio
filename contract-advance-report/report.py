#!/usr/bin/env python3
"""Отчёт по оплате работ и договоров на дату.

Запуск:  python report.py [--date 2026-11-10] [--data-dir data] [--out report.csv]
Только стандартная библиотека. Деньги — Decimal, до копейки.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
DEFAULT_DATE = date(2026, 11, 10)

ACCEPTED, CANCELLED, PLANNED = "accepted", "cancelled", "planned"
STATUS_RU = {ACCEPTED: "принята", CANCELLED: "отменена", PLANNED: "запланирована"}
PAYMENT_STATUSES = {"paid", "queued", "refunded"}
WORK_STATUSES = {"planned", "done", "cancelled"}


class DataError(ValueError):
    """Ошибка во входных данных, с которой отчёт строить нельзя."""


# ---------------------------------------------------------------- модель

@dataclass(frozen=True)
class Contract:
    contract_id: str
    contractor: str
    amount: Decimal
    signed_at: date | None = None


@dataclass(frozen=True)
class Work:
    work_id: str
    contract_id: str
    title: str
    price: Decimal
    status: str = "planned"
    completed_at: date | None = None
    cancelled_at: date | None = None


@dataclass(frozen=True)
class Payment:
    payment_id: str
    contract_id: str
    work_id: str | None
    purpose: str
    amount: Decimal
    status: str
    created_at: date | None = None
    paid_at: date | None = None
    refunded_at: date | None = None


@dataclass
class WorkLine:
    work: Work
    status: str
    paid: Decimal = ZERO

    @property
    def remaining(self) -> Decimal:
        if self.status == CANCELLED:
            return ZERO
        return self.work.price - self.paid


@dataclass
class Allocation:
    payment_id: str
    work_id: str | None  # None — аванс, не закрытый работами
    amount: Decimal


@dataclass
class ContractReport:
    contract: Contract
    works: list[WorkLine]
    paid: Decimal
    allocations: list[Allocation] = field(default_factory=list)
    queued: Decimal = ZERO

    @property
    def remaining_after_queue(self) -> Decimal:
        """Останется после оплаты очереди; отрицательное — очередь больше долга."""
        return self.remaining - self.queued

    @property
    def works_total(self) -> Decimal:
        return sum((w.work.price for w in self.works if w.status != CANCELLED), ZERO)

    @property
    def distributed(self) -> Decimal:
        return sum((w.paid for w in self.works), ZERO)

    @property
    def unallocated(self) -> Decimal:
        return self.paid - self.distributed

    @property
    def remaining(self) -> Decimal:
        return self.works_total - self.distributed


@dataclass
class Report:
    on_date: date
    contracts: list[ContractReport]
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- разбор

def parse_money(value: str, where: str) -> Decimal:
    try:
        d = Decimal(value.strip())
    except (InvalidOperation, AttributeError):
        raise DataError(f"{where}: не сумма: {value!r}") from None
    if d != d.quantize(CENT):
        raise DataError(f"{where}: больше двух знаков после запятой: {value!r}")
    if d < 0:
        raise DataError(f"{where}: отрицательная сумма: {value!r}")
    return d.quantize(CENT)


def parse_date(value: str | None, where: str) -> date | None:
    if value is None or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise DataError(f"{where}: не дата: {value!r}") from None


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_data(data_dir: Path) -> tuple[list[Contract], list[Work], list[Payment]]:
    contracts = [
        Contract(
            r["contract_id"].strip(), r["contractor"].strip(),
            parse_money(r["amount"], f"contracts {r['contract_id']}"),
            parse_date(r.get("signed_at"), f"contracts {r['contract_id']}"),
        )
        for r in _read_csv(data_dir / "contracts.csv")
    ]
    works = []
    for r in _read_csv(data_dir / "works.csv"):
        w = f"works {r['work_id']}"
        works.append(Work(
            r["work_id"].strip(), r["contract_id"].strip(), r["title"].strip(),
            parse_money(r["price"], w), r["status"].strip(),
            parse_date(r.get("completed_at"), w), parse_date(r.get("cancelled_at"), w),
        ))
    payments = []
    for r in _read_csv(data_dir / "payments.csv"):
        w = f"payments {r['payment_id']}"
        payments.append(Payment(
            r["payment_id"].strip(), r["contract_id"].strip(), (r.get("work_id") or "").strip() or None,
            r["purpose"].strip(), parse_money(r["amount"], w), r["status"].strip(),
            parse_date(r.get("created_at"), w), parse_date(r.get("paid_at"), w),
            parse_date(r.get("refunded_at"), w),
        ))
    return contracts, works, payments


# ---------------------------------------------------------------- правила на дату

def work_status_on(work: Work, on: date) -> str:
    """Статус работы на дату восстанавливается по датам, а не по статусу выгрузки."""
    if work.cancelled_at is not None and work.cancelled_at <= on:
        return CANCELLED
    if work.completed_at is not None and work.completed_at <= on:
        return ACCEPTED
    return PLANNED


def payment_amount_on(p: Payment, on: date) -> Decimal:
    """Сколько денег по платежу реально у подрядчика на дату."""
    if p.status == "queued":
        return ZERO
    if p.paid_at is None or p.paid_at > on:
        return ZERO
    if p.status == "refunded" and (p.refunded_at is None or p.refunded_at <= on):
        return ZERO
    return p.amount


def queued_amount_on(p: Payment, on: date) -> Decimal:
    """Сколько по платежу стоит в очереди на дату: заведён в учёт, но деньги ещё не ушли.

    queued из выгрузки — если created_at <= даты. Платёж, оплаченный позже даты
    (paid/refunded с paid_at > даты), на дату тоже стоял в очереди.
    """
    if p.created_at is None or p.created_at > on:
        return ZERO
    if p.status == "queued":
        return p.amount
    if p.paid_at is not None and p.paid_at > on:
        return p.amount
    return ZERO


def natural_key(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def validate(contracts, works, payments) -> list[str]:
    """Жёсткие ошибки — исключение; мягкие несоответствия — предупреждения."""
    warnings: list[str] = []
    cids = {c.contract_id for c in contracts}
    if len(cids) != len(contracts):
        raise DataError("повторяющийся contract_id")
    wmap = {w.work_id: w for w in works}
    if len(wmap) != len(works):
        raise DataError("повторяющийся work_id")
    if len({p.payment_id for p in payments}) != len(payments):
        raise DataError("повторяющийся payment_id")
    for w in works:
        if w.contract_id not in cids:
            raise DataError(f"работа {w.work_id}: неизвестный договор {w.contract_id}")
        if w.status not in WORK_STATUSES:
            raise DataError(f"работа {w.work_id}: неизвестный статус {w.status!r}")
        if w.status == "done" and w.completed_at is None:
            warnings.append(f"{w.work_id}: статус done без completed_at — считается не принятой")
        if w.status == "cancelled" and w.cancelled_at is None:
            warnings.append(f"{w.work_id}: статус cancelled без cancelled_at — считается не отменённой")
    for p in payments:
        if p.contract_id not in cids:
            raise DataError(f"платёж {p.payment_id}: неизвестный договор {p.contract_id}")
        if p.status not in PAYMENT_STATUSES:
            raise DataError(f"платёж {p.payment_id}: неизвестный статус {p.status!r}")
        if p.work_id is not None:
            if p.work_id not in wmap:
                raise DataError(f"платёж {p.payment_id}: неизвестная работа {p.work_id}")
            if wmap[p.work_id].contract_id != p.contract_id:
                raise DataError(f"платёж {p.payment_id}: работа {p.work_id} из другого договора")
        if p.status in ("paid", "refunded") and p.paid_at is None:
            warnings.append(f"{p.payment_id}: статус {p.status} без paid_at — не учитывается")
        if p.status == "queued" and p.created_at is None:
            warnings.append(f"{p.payment_id}: queued без created_at — не попадает в очередь")
        if p.status == "refunded" and p.refunded_at is None:
            warnings.append(f"{p.payment_id}: refunded без refunded_at — считается возвращённым")
    return warnings


# ---------------------------------------------------------------- расчёт

def build_report(contracts, works, payments, on: date = DEFAULT_DATE) -> Report:
    warnings = validate(contracts, works, payments)
    result = []
    for c in sorted(contracts, key=lambda c: natural_key(c.contract_id)):
        lines = {
            w.work_id: WorkLine(w, work_status_on(w, on))
            for w in sorted((w for w in works if w.contract_id == c.contract_id),
                            key=lambda w: natural_key(w.work_id))
        }
        cps = sorted(
            (p for p in payments if p.contract_id == c.contract_id),
            key=lambda p: (p.paid_at or date.max, natural_key(p.payment_id)),
        )
        paid = ZERO
        allocations: list[Allocation] = []
        pool: list[list] = []  # [payment_id, остаток]

        # 1. Привязанные платежи — своей работе (не больше её остатка).
        for p in cps:
            amount = payment_amount_on(p, on)
            if amount == 0:
                continue
            paid += amount
            if p.work_id is None:
                continue
            line = lines[p.work_id]
            take = min(amount, line.remaining) if line.status != CANCELLED else ZERO
            if take > 0:
                line.paid += take
                allocations.append(Allocation(p.payment_id, p.work_id, take))
            if amount - take > 0:
                warnings.append(
                    f"{p.payment_id}: {amount - take} не легло на {p.work_id} "
                    f"({STATUS_RU[line.status]}) — распределено как платёж по договору")
                pool.append([p.payment_id, amount - take])

        # 2. Платежи без привязки — по очереди работ.
        for p in cps:
            if p.work_id is None:
                amount = payment_amount_on(p, on)
                if amount > 0:
                    pool.append([p.payment_id, amount])

        order = sorted((l for l in lines.values() if l.status == ACCEPTED),
                       key=lambda l: (l.work.completed_at, natural_key(l.work.work_id)))
        order += [l for l in lines.values() if l.status == PLANNED]  # уже по work_id

        for entry in pool:
            for line in order:
                if entry[1] == 0:
                    break
                take = min(entry[1], line.remaining)
                if take > 0:
                    line.paid += take
                    entry[1] -= take
                    allocations.append(Allocation(entry[0], line.work.work_id, take))
            if entry[1] > 0:
                allocations.append(Allocation(entry[0], None, entry[1]))

        queued = sum((queued_amount_on(p, on) for p in cps), ZERO)
        result.append(ContractReport(c, list(lines.values()), paid, allocations, queued))
    return Report(on, result, warnings)


# ---------------------------------------------------------------- вывод

def fmt(d: Decimal) -> str:
    return f"{d:,.2f}".replace(",", " ")


def _table(headers: list[str], rows: list[list[str]], right: set[int]) -> str:
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h)
              for i, h in enumerate(headers)]

    def line(cells):
        return "  ".join(c.rjust(widths[i]) if i in right else c.ljust(widths[i])
                         for i, c in enumerate(cells))
    sep = "  ".join("-" * w for w in widths)
    return "\n".join([line(headers), sep, *(line(r) for r in rows)])


def render_text(report: Report) -> str:
    out = [f"Отчёт на {report.on_date.isoformat()}", "", "Работы"]
    rows = []
    for cr in report.contracts:
        for l in cr.works:
            rows.append([cr.contract.contract_id, l.work.work_id, l.work.title,
                         STATUS_RU[l.status], fmt(l.work.price), fmt(l.paid), fmt(l.remaining)])
    out.append(_table(["Договор", "Работа", "Название", "Статус на дату",
                       "Цена", "Выплачено", "Осталось"], rows, {4, 5, 6}))
    out += ["", "Договоры"]
    rows = [[cr.contract.contract_id, cr.contract.contractor, fmt(cr.contract.amount),
             fmt(cr.works_total), fmt(cr.paid), fmt(cr.distributed),
             fmt(cr.unallocated), fmt(cr.remaining), fmt(cr.queued),
             fmt(cr.remaining_after_queue)] for cr in report.contracts]
    out.append(_table(["Договор", "Подрядчик", "Сумма договора", "Работы без отменённых",
                       "Выплачено", "Распределено по работам", "Аванс сверх работ",
                       "Осталось оплатить", "В очереди на оплату",
                       "Останется после оплаты очереди"], rows, {2, 3, 4, 5, 6, 7, 8, 9}))
    out += ["", "Как распределены платежи"]
    rows = [[cr.contract.contract_id, a.payment_id,
             a.work_id or "аванс, не закрытый работами", fmt(a.amount)]
            for cr in report.contracts for a in cr.allocations]
    out.append(_table(["Договор", "Платёж", "Куда", "Сумма"], rows, {3}))
    if report.warnings:
        out += ["", "Предупреждения"] + [f"- {w}" for w in report.warnings]
    return "\n".join(out)


CSV_HEADERS = ["Тип строки", "Договор", "Работа", "Название / подрядчик", "Статус на дату",
               "Цена / работы без отменённых", "Выплачено", "Осталось оплатить",
               "Сумма договора", "Распределено по работам", "Аванс сверх работ",
               "В очереди на оплату", "Останется после оплаты очереди"]


def write_csv(report: Report, path: Path) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Дата отчёта", report.on_date.isoformat()])
        w.writerow(CSV_HEADERS)
        for cr in report.contracts:
            for l in cr.works:
                w.writerow(["работа", cr.contract.contract_id, l.work.work_id, l.work.title,
                            STATUS_RU[l.status], l.work.price, l.paid, l.remaining, "", "", "", "", ""])
            w.writerow(["итого по договору", cr.contract.contract_id, "", cr.contract.contractor,
                        "", cr.works_total, cr.paid, cr.remaining, cr.contract.amount,
                        cr.distributed, cr.unallocated, cr.queued, cr.remaining_after_queue])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Отчёт по оплате работ на дату")
    ap.add_argument("--date", type=date.fromisoformat, default=DEFAULT_DATE,
                    help="дата отчёта YYYY-MM-DD (по умолчанию 2026-11-10)")
    ap.add_argument("--data-dir", type=Path, default=Path(__file__).parent / "data")
    ap.add_argument("--out", type=Path, default=Path("report.csv"))
    args = ap.parse_args(argv)
    try:
        report = build_report(*load_data(args.data_dir), on=args.date)
    except DataError as e:
        print(f"Ошибка в данных: {e}", file=sys.stderr)
        return 2
    print(render_text(report))
    write_csv(report, args.out)
    print(f"\nCSV: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
