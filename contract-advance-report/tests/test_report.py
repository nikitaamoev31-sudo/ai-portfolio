import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import report as r  # noqa: E402

D = Decimal
ON = date(2026, 11, 10)


def contract(cid="C", amount="300.00"):
    return r.Contract(cid, "Подрядчик", D(amount))


def work(wid, price="100.00", completed=None, cancelled=None, cid="C"):
    status = "cancelled" if cancelled else "done" if completed else "planned"
    return r.Work(wid, cid, wid, D(price), status,
                  date.fromisoformat(completed) if completed else None,
                  date.fromisoformat(cancelled) if cancelled else None)


def pay(pid, amount, paid=None, status="paid", work_id=None, refunded=None, cid="C",
        created=None):
    return r.Payment(pid, cid, work_id, "", D(amount), status,
                     date.fromisoformat(created) if created else None,
                     date.fromisoformat(paid) if paid else None,
                     date.fromisoformat(refunded) if refunded else None)


def build(works, payments, on=ON, contracts=None):
    rep = r.build_report(contracts or [contract()], works, payments, on)
    cr = rep.contracts[0]
    return cr, {l.work.work_id: l for l in cr.works}


# ---------- дата отчёта

def test_payment_on_report_date_is_counted():
    cr, _ = build([work("W-1", completed="2026-11-01")], [pay("P-1", "50.00", paid="2026-11-10")])
    assert cr.paid == D("50.00")


def test_payment_after_report_date_is_not_counted():
    cr, ws = build([work("W-1", completed="2026-11-01")], [pay("P-1", "50.00", paid="2026-11-11")])
    assert cr.paid == 0
    assert ws["W-1"].remaining == D("100.00")


# ---------- queued / refunded

def test_queued_payment_is_not_paid():
    cr, ws = build([work("W-1", completed="2026-11-01")], [pay("P-1", "100.00", status="queued")])
    assert cr.paid == 0 and ws["W-1"].paid == 0


def test_refunded_before_date_is_zero():
    cr, _ = build([work("W-1")], [pay("P-1", "50.00", paid="2026-09-02",
                                      status="refunded", refunded="2026-09-10")])
    assert cr.paid == 0


def test_refunded_on_report_date_is_zero():
    cr, _ = build([work("W-1")], [pay("P-1", "50.00", paid="2026-09-02",
                                      status="refunded", refunded="2026-11-10")])
    assert cr.paid == 0


def test_refunded_after_date_still_counts():
    cr, _ = build([work("W-1")], [pay("P-1", "50.00", paid="2026-09-02",
                                      status="refunded", refunded="2026-11-11")])
    assert cr.paid == D("50.00")


# ---------- очередь на оплату

def test_queued_created_before_date_is_in_queue():
    cr, _ = build([work("W-1", completed="2026-11-01"), work("W-2")],
                  [pay("P-1", "60.00", paid="2026-09-01"),
                   pay("P-2", "100.00", status="queued", created="2026-11-01")])
    assert cr.paid == D("60.00")
    assert cr.remaining == D("140.00")
    assert cr.queued == D("100.00")
    assert cr.remaining_after_queue == D("40.00")


def test_queued_created_on_date_is_in_queue_after_date_is_not():
    cr, _ = build([work("W-1")], [pay("P-1", "30.00", status="queued", created="2026-11-10"),
                                  pay("P-2", "20.00", status="queued", created="2026-11-11")])
    assert cr.queued == D("30.00")


def test_paid_after_date_was_queued_on_date():
    cr, _ = build([work("W-1")], [pay("P-1", "40.00", paid="2026-11-12", created="2026-11-09")])
    assert cr.paid == 0
    assert cr.queued == D("40.00")
    assert cr.remaining_after_queue == D("60.00")


def test_queue_larger_than_debt_gives_negative_after_queue():
    cr, _ = build([work("W-1")], [pay("P-1", "150.00", status="queued", created="2026-11-01")])
    assert cr.remaining_after_queue == D("-50.00")


# ---------- статус работы на дату

def test_work_accepted_after_date_is_planned():
    _, ws = build([work("W-1", completed="2026-11-11")], [])
    assert ws["W-1"].status == r.PLANNED


def test_work_accepted_on_date_is_accepted():
    _, ws = build([work("W-1", completed="2026-11-10")], [])
    assert ws["W-1"].status == r.ACCEPTED


def test_accepted_works_are_paid_before_planned_even_with_lower_number():
    # W-1 запланирована, W-2 принята — аванс сначала на W-2
    _, ws = build([work("W-1"), work("W-2", completed="2026-10-01")],
                  [pay("P-1", "120.00", paid="2026-09-01")])
    assert ws["W-2"].paid == D("100.00")
    assert ws["W-1"].paid == D("20.00")


def test_accepted_works_ordered_by_completed_at():
    _, ws = build([work("W-1", completed="2026-10-05"), work("W-2", completed="2026-10-01")],
                  [pay("P-1", "150.00", paid="2026-09-01")])
    assert ws["W-2"].paid == D("100.00")
    assert ws["W-1"].paid == D("50.00")


# ---------- отменённая работа

def test_cancelled_work_gets_nothing_and_is_not_owed():
    cr, ws = build([work("W-1", cancelled="2026-10-12"), work("W-2")],
                   [pay("P-1", "150.00", paid="2026-09-01")])
    assert ws["W-1"].paid == 0 and ws["W-1"].remaining == 0
    assert cr.works_total == D("100.00")
    assert ws["W-2"].paid == D("100.00")
    assert cr.unallocated == D("50.00")
    assert cr.remaining == 0


def test_cancelled_after_date_is_still_planned():
    cr, ws = build([work("W-1", cancelled="2026-11-11")], [])
    assert ws["W-1"].status == r.PLANNED
    assert cr.remaining == D("100.00")


def test_linked_payment_to_cancelled_work_goes_to_contract_pool():
    cr, ws = build([work("W-1", cancelled="2026-10-01"), work("W-2")],
                   [pay("P-1", "30.00", paid="2026-09-01", work_id="W-1")])
    assert ws["W-1"].paid == 0
    assert ws["W-2"].paid == D("30.00")
    assert any("P-1" in w for w in r.build_report(
        [contract()], [work("W-1", cancelled="2026-10-01"), work("W-2")],
        [pay("P-1", "30.00", paid="2026-09-01", work_id="W-1")], ON).warnings)


# ---------- привязанный платёж

def test_linked_payment_goes_to_its_work_first():
    # аванс 100 мог бы целиком лечь на W-1, но привязанный платёж к W-1 приоритетнее
    _, ws = build([work("W-1", completed="2026-10-01"), work("W-2")],
                  [pay("P-1", "100.00", paid="2026-09-01"),
                   pay("P-2", "15.00", paid="2026-10-25", work_id="W-1")])
    assert ws["W-1"].paid == D("100.00")
    assert ws["W-2"].paid == D("15.00")


def test_linked_payment_excess_over_price_goes_to_pool():
    _, ws = build([work("W-1"), work("W-2")],
                  [pay("P-1", "130.00", paid="2026-09-01", work_id="W-2")])
    assert ws["W-2"].paid == D("100.00")
    assert ws["W-1"].paid == D("30.00")


# ---------- переплата

def test_overpayment_beyond_accepted_goes_to_planned():
    cr, ws = build([work("W-1", completed="2026-10-01"), work("W-2")],
                   [pay("P-1", "150.00", paid="2026-09-01")])
    assert ws["W-1"].paid == D("100.00")
    assert ws["W-2"].paid == D("50.00")
    assert cr.unallocated == 0


def test_overpayment_beyond_all_works_is_unallocated_advance():
    cr, ws = build([work("W-1", completed="2026-10-01")],
                   [pay("P-1", "130.00", paid="2026-09-01")])
    assert ws["W-1"].paid == D("100.00") and ws["W-1"].remaining == 0
    assert cr.paid == D("130.00")
    assert cr.distributed == D("100.00")
    assert cr.unallocated == D("30.00")
    assert cr.allocations[-1] == r.Allocation("P-1", None, D("30.00"))


# ---------- деньги и данные

def test_money_is_decimal_to_kopeck():
    cr, ws = build([work("W-1", price="0.30", completed="2026-10-01")],
                   [pay("P-1", "0.10", paid="2026-09-01"), pay("P-2", "0.20", paid="2026-09-02")])
    assert ws["W-1"].remaining == D("0.00")
    assert isinstance(cr.paid, Decimal)


def test_rejects_fractions_of_kopeck():
    with pytest.raises(r.DataError):
        r.parse_money("1.005", "x")


def test_rejects_payment_to_work_of_other_contract():
    with pytest.raises(r.DataError):
        r.build_report([contract("A"), contract("B")], [work("W-1", cid="B")],
                       [pay("P-1", "1.00", paid="2026-09-01", work_id="W-1", cid="A")], ON)


# ---------- реальные данные

@pytest.fixture(scope="module")
def data():
    return r.load_data(ROOT / "data")


def by_id(rep):
    works = {l.work.work_id: l for cr in rep.contracts for l in cr.works}
    contracts = {cr.contract.contract_id: cr for cr in rep.contracts}
    return works, contracts


def test_real_data_2026_11_10(data):
    works, contracts = by_id(r.build_report(*data, on=ON))
    d1, d2 = contracts["D-1"], contracts["D-2"]
    assert (d1.works_total, d1.paid, d1.distributed, d1.unallocated, d1.remaining) == (
        D("500000.00"), D("315000.00"), D("315000.00"), D("0.00"), D("185000.00"))
    assert (d2.works_total, d2.paid, d2.distributed, d2.unallocated, d2.remaining) == (
        D("90000.00"), D("75000.00"), D("75000.00"), D("0.00"), D("15000.00"))
    assert (d1.queued, d1.remaining_after_queue) == (D("150000.00"), D("35000.00"))
    assert (d2.queued, d2.remaining_after_queue) == (D("0.00"), D("15000.00"))
    expected = {"W-11": "0", "W-12": "0", "W-13": "0", "W-14": "0", "W-15": "85000",
                "W-16": "100000", "W-21": "0", "W-22": "0", "W-23": "15000"}
    assert {k: works[k].remaining for k in expected} == {k: D(v) for k, v in expected.items()}
    assert works["W-23"].status == r.PLANNED
    assert works["W-13"].status == r.CANCELLED


def test_real_data_2026_11_12_shows_d2_overpayment(data):
    works, contracts = by_id(r.build_report(*data, on=date(2026, 11, 12)))
    d2 = contracts["D-2"]
    assert d2.paid == D("95000.00")
    assert d2.unallocated == D("5000.00")
    assert d2.remaining == 0
    assert works["W-23"].status == r.ACCEPTED


def test_cli_writes_csv(tmp_path, capsys):
    out = tmp_path / "report.csv"
    assert r.main(["--date", "2026-11-10", "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8-sig")
    assert ("итого по договору,D-1,,Студия «Свет»,,500000.00,315000.00,185000.00,"
            "600000.00,315000.00,0.00,150000.00,35000.00") in text
    assert "Отчёт на 2026-11-10" in capsys.readouterr().out
