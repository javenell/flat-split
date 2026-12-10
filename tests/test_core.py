"""Tests for the HA-independent parts of Flat Split. Run: python -m pytest tests"""

import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "custom_components", "flatsplit"))

from ledger import Ledger, LedgerError, allocate, compute_shares, occurrence  # noqa: E402
from receipt_text import parse_ai_receipt  # noqa: E402
from statements import parse_amount, parse_statement  # noqa: E402


def make_flat():
    led = Ledger()
    a = led.save_member("Alex")["id"]
    b = led.save_member("Bo")["id"]
    c = led.save_member("Cam")["id"]
    return led, a, b, c


# -- splitting ---------------------------------------------------------------


def test_allocate_sums_exactly():
    parts = allocate(1000, {"a": 1, "b": 1, "c": 1})
    assert sum(parts.values()) == 1000
    assert sorted(parts.values()) == [333, 333, 334]


def test_allocate_negative():
    parts = allocate(-1000, {"a": 1, "b": 1, "c": 1})
    assert sum(parts.values()) == -1000


def test_exact_must_match_total():
    with pytest.raises(LedgerError):
        compute_shares(1000, {"mode": "exact", "amounts": {"a": 500, "b": 400}})
    assert compute_shares(1000, {"mode": "exact", "amounts": {"a": 600, "b": 400}}) == {"a": 600, "b": 400}


def test_shares_weighted():
    assert compute_shares(900, {"mode": "shares", "weights": {"a": 2, "b": 1}}) == {"a": 600, "b": 300}


def test_items_with_tax_gap_spread_proportionally():
    items = [
        {"name": "Milk", "amount": 300, "members": ["a", "b", "c"]},
        {"name": "Beer", "amount": 2000, "members": ["a"]},
        {"name": "Discount", "amount": -100, "members": ["a"]},
    ]
    # Items sum to 2200; receipt total 2420 (10% surcharge)
    shares = compute_shares(2420, {"mode": "items"}, items)
    assert sum(shares.values()) == 2420
    assert shares["a"] == 2200  # (100 + 2000 - 100) * 1.1
    assert shares["b"] == 110


def test_item_without_members_rejected():
    with pytest.raises(LedgerError):
        compute_shares(100, {"mode": "items"}, [{"name": "x", "amount": 100, "members": []}])


# -- balances & settlement -----------------------------------------------------


def test_balances_and_settlement_flow():
    led, a, b, c = make_flat()
    led.save_expense({"title": "Groceries", "payer": a, "total": 9000, "split": {"mode": "equal", "members": [a, b, c]}})
    bal = led.balances()
    assert bal[a]["settled"] == 6000
    assert bal[b]["settled"] == -3000
    plan = led.settlements()
    assert {(p["from"], p["to"], p["amount"]) for p in plan} == {(b, a, 3000), (c, a, 3000)}

    pay = led.add_payment(b, a, 3000)
    # Pending payment drops out of suggestions but isn't settled yet
    assert led.balances()[b]["settled"] == -3000
    assert led.balances()[b]["projected"] == 0
    assert {(p["from"], p["to"]) for p in led.settlements()} == {(c, a)}

    led.confirm_payment(pay["id"], "user-a")
    assert led.balances()[b]["settled"] == 0


def test_draft_expense_not_counted():
    led, a, b, c = make_flat()
    led.save_expense({"title": "Power", "payer": a, "total": 0, "status": "draft", "split": {"mode": "equal", "members": [a, b]}})
    assert led.balances()[a]["settled"] == 0


# -- recurring -------------------------------------------------------------------


def test_month_end_occurrences_dont_drift():
    start = date(2026, 1, 31)
    assert [occurrence(start, "monthly", i) for i in range(4)] == [
        date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30)
    ]


def test_run_recurring_catches_up_once():
    led, a, b, c = make_flat()
    led.save_recurring({"title": "Rent", "payer": a, "amount": 60000, "frequency": "weekly",
                        "start_date": "2026-11-01", "split": {"mode": "equal", "members": [a, b, c]}})
    created = led.run_recurring(date(2026, 11, 22))
    assert [e["date"] for e in created] == ["2026-11-01", "2026-11-08", "2026-11-15", "2026-11-22"]
    assert led.run_recurring(date(2026, 11, 22)) == []
    assert led.balances()[a]["settled"] == 4 * 40000


def test_variable_recurring_creates_draft():
    led, a, b, c = make_flat()
    led.save_recurring({"title": "Power", "payer": a, "amount": 0, "frequency": "monthly",
                        "start_date": "2026-12-01", "split": {"mode": "equal", "members": [a, b, c]}})
    (exp,) = led.run_recurring(date(2026, 12, 5))
    assert exp["status"] == "draft"
    exp2 = led.save_expense({**exp, "total": 15000})
    assert exp2["status"] == "active"
    assert sum(exp2["shares"].values()) == 15000


# -- statements & reconciliation ---------------------------------------------------

NZ_CSV = """Account,12-3456-7890123-00
Date,Amount,Payee,Particulars,Code,Reference,Tran Type
03/12/2026,-30.00,Bo Smith,flat,,groceries,DEBIT
14/12/2026,25.50,Cam,,,,CREDIT
14/12/2026,-4.50,Coffee Co,,,,EFTPOS
14/12/2026,-4.50,Coffee Co,,,,EFTPOS
"""


def test_parse_csv_dmy_and_duplicates_kept():
    rows = parse_statement(NZ_CSV, "stmt.csv")
    assert len(rows) == 4
    assert rows[0]["date"] == "2026-12-03"
    assert rows[0]["amount"] == -3000
    assert "Bo Smith" in rows[0]["description"]
    assert rows[2]["key"] != rows[3]["key"]


def test_parse_debit_credit_columns_mdy():
    text = "Posted Date,Description,Debit,Credit\n12/31/2026,Rent,600.00,\n01/02/2027,Refund,,12.34\n"
    rows = parse_statement(text, "x.csv")
    assert [(r["date"], r["amount"]) for r in rows] == [("2026-12-31", -60000), ("2027-01-02", 1234)]


def test_parse_ofx():
    text = """OFXHEADER:100
<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKTRANLIST>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261203120000<TRNAMT>-30.00<FITID>abc1<NAME>BO SMITH<MEMO>flat
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261204<TRNAMT>12.00<FITID>abc2<NAME>X
</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>"""
    rows = parse_statement(text, "s.ofx")
    assert [(r["date"], r["amount"]) for r in rows] == [("2026-12-03", -3000), ("2026-12-04", 1200)]


@pytest.mark.parametrize("raw,cents", [
    ("1,234.56", 123456), ("-$12.00", -1200), ("(12.00)", -1200), ("12.00 DR", -1200),
    ("€12,50", 1250), ("1.234,56", 123456), ("", None),
])
def test_parse_amount(raw, cents):
    assert parse_amount(raw) == cents


def test_reconcile_and_reimport_dedupes():
    led, a, b, c = make_flat()
    led.save_expense({"title": "Groceries", "payer": a, "total": 9000, "split": {"mode": "equal", "members": [a, b, c]}})
    pay = led.add_payment(b, a, 3000, "2026-12-02")
    rows = parse_statement(NZ_CSV, "stmt.csv")
    assert led.add_transactions(b, rows) == {"added": 4, "duplicates": 0}
    assert led.add_transactions(b, rows) == {"added": 0, "duplicates": 4}

    sugg = led.suggestions()
    (tx_id,) = [t for t, p in sugg.items() if p == [pay["id"]]]
    led.reconcile(pay["id"], tx_id)
    assert led.data["payments"][pay["id"]]["status"] == "reconciled"
    assert led.balances()[b]["settled"] == 0

    # Unlinking reverts the payment to pending
    led.unlink_transaction(tx_id)
    assert led.data["payments"][pay["id"]]["status"] == "pending"


def test_transaction_to_expense_and_payment():
    led, a, b, c = make_flat()
    led.add_transactions(b, parse_statement(NZ_CSV, "stmt.csv"))
    txs = sorted(led.data["transactions"].values(), key=lambda t: t["date"])
    coffee = [t for t in txs if "Coffee" in t["description"]][0]
    exp = led.save_expense({"title": "Coffee", "payer": b, "total": -coffee["amount"],
                            "split": {"mode": "equal", "members": [b, c]}, "transaction_id": coffee["id"]})
    assert led.data["transactions"][coffee["id"]]["status"] == "expense"
    led.delete_expense(exp["id"])
    assert led.data["transactions"][coffee["id"]]["status"] == "new"

    credit = [t for t in txs if t["amount"] == 2550][0]
    pay = led.payment_from_transaction(credit["id"], c)
    assert (pay["from"], pay["to"], pay["status"]) == (c, b, "reconciled")


def test_member_with_history_is_deactivated_not_deleted():
    led, a, b, c = make_flat()
    led.save_expense({"title": "x", "payer": a, "total": 100, "split": {"mode": "equal", "members": [a, b]}})
    assert led.delete_member(b) == "deactivated"
    assert led.delete_member(c) == "deleted"


# -- AI receipt parsing ----------------------------------------------------------------


def test_parse_ai_receipt_from_fenced_text():
    text = '```json\n{"merchant":"Fresh Mart","date":"2026-12-09","total":"$23.40",' \
           '"items":[{"name":"Milk","amount":3.2},{"name":"Bread","amount":"4.20"},{"name":"Promo","amount":-1}]}\n```'
    out = parse_ai_receipt(text)
    assert out["total"] == 2340
    assert [i["amount"] for i in out["items"]] == [320, 420, -100]
    assert out["date"] == "2026-12-09"


# -- shared flat account -----------------------------------------------------------


def test_flat_account_pays_and_receives_but_never_shares():
    led, a, b, c = make_flat()
    acct = led.save_member("Flat account", kind="account")["id"]
    assert acct not in led.active_member_ids()  # not included in default splits
    with pytest.raises(LedgerError):
        led.save_member("Flat account", user_id="u1", member_id=acct)
    with pytest.raises(LedgerError):
        led.save_expense({"title": "x", "payer": a, "total": 300, "split": {"mode": "equal", "members": [a, acct]}})

    # Rent paid from the joint account: everyone owes the account.
    led.save_expense({"title": "Rent", "payer": acct, "total": 90000, "split": {"mode": "equal", "members": [a, b, c]}})
    assert led.balances()[acct]["settled"] == 90000
    plan = led.settlements()
    assert {(t["from"], t["to"], t["amount"]) for t in plan} == {(a, acct, 30000), (b, acct, 30000), (c, acct, 30000)}

    # Paying into the account settles it straight away (auto-confirmed).
    p = led.add_payment(a, acct, 30000)
    assert p["status"] == "confirmed"
    assert led.balances()[a]["settled"] == 0

    # Money *out* of the account to a person still needs that person to confirm.
    assert led.add_payment(acct, b, 500)["status"] == "pending"
    assert led.balances()[acct]["settled"] == 60000


def test_recurring_from_flat_account():
    led, a, b, c = make_flat()
    acct = led.save_member("Flat account", kind="account")["id"]
    led.save_recurring({"title": "Rent", "payer": acct, "amount": 75000, "frequency": "weekly",
                        "start_date": "2026-12-01", "split": {"mode": "equal", "members": led.active_member_ids()}})
    assert len(led.run_recurring(date(2026, 12, 8))) == 2
    assert led.balances()[acct]["settled"] == 150000
