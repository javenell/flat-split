"""Core ledger logic for Flat Split.

This module is deliberately free of Home Assistant imports so it can be
unit-tested on its own. All money is stored as integer cents.
"""

from __future__ import annotations

import calendar
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

PAYMENT_PENDING = "pending"
PAYMENT_CONFIRMED = "confirmed"
PAYMENT_RECONCILED = "reconciled"
SETTLED_PAYMENT_STATES = (PAYMENT_CONFIRMED, PAYMENT_RECONCILED)
AUTO_CONFIRMED = "auto"  # confirmed_by value for payments into a shared account

EXPENSE_ACTIVE = "active"
EXPENSE_DRAFT = "draft"

KIND_PERSON = "person"
KIND_ACCOUNT = "account"

TX_NEW = "new"
TX_EXPENSE = "expense"
TX_PAYMENT = "payment"
TX_IGNORED = "ignored"

SPLIT_MODES = ("equal", "shares", "exact", "items")
FREQUENCIES = ("weekly", "fortnightly", "monthly", "quarterly", "yearly")

# Safety cap so a recurring cost with an old start date can't create
# thousands of expenses in one go.
MAX_RECURRING_CATCHUP = 60
MATCH_WINDOW_DAYS = 7


class LedgerError(ValueError):
    """Raised for invalid user input."""


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as err:
        raise LedgerError(f"Invalid date: {value!r}") from err


def to_cents(value: Any) -> int:
    """Convert a number or numeric string in currency units to cents."""
    if isinstance(value, bool):
        raise LedgerError("Invalid amount")
    if isinstance(value, int):
        return value * 100
    try:
        text = str(value).strip().replace(",", "").replace("$", "")
        return int(round(float(text) * 100))
    except (TypeError, ValueError) as err:
        raise LedgerError(f"Invalid amount: {value!r}") from err


# ---------------------------------------------------------------------------
# Splitting
# ---------------------------------------------------------------------------


def allocate(total: int, weights: Dict[str, float]) -> Dict[str, int]:
    """Split ``total`` cents across keys in proportion to ``weights``.

    Uses the largest-remainder method so the parts always add up to
    ``total`` exactly. Ties go to the earlier key, which keeps results stable.
    """
    weights = {k: float(w) for k, w in weights.items() if float(w) > 0}
    if not weights:
        raise LedgerError("Nobody to split between")
    sign = -1 if total < 0 else 1
    remaining = abs(total)
    weight_sum = sum(weights.values())
    exact = {k: remaining * w / weight_sum for k, w in weights.items()}
    result = {k: int(v) for k, v in exact.items()}
    leftover = remaining - sum(result.values())
    order = sorted(
        weights.keys(),
        key=lambda k: (-(exact[k] - result[k]), list(weights).index(k)),
    )
    for key in order[:leftover]:
        result[key] += 1
    return {k: sign * v for k, v in result.items()}


def compute_shares(total: int, split: Dict[str, Any], items: Optional[List[dict]] = None) -> Dict[str, int]:
    """Work out how much of ``total`` each member owes.

    ``split`` is one of:
      {"mode": "equal",  "members": [ids]}
      {"mode": "shares", "weights": {id: weight}}
      {"mode": "exact",  "amounts": {id: cents}}
      {"mode": "items"}  with ``items`` = [{"name", "amount": cents, "members": [ids]}]

    For itemised splits, any gap between the item sum and the receipt total
    (tax, rounding, a discount line you didn't enter) is spread over people
    in proportion to what their items cost.
    """
    mode = split.get("mode", "equal")
    if mode == "equal":
        members = list(dict.fromkeys(split.get("members") or []))
        return allocate(total, {m: 1 for m in members})
    if mode == "shares":
        return allocate(total, split.get("weights") or {})
    if mode == "exact":
        amounts = {k: int(v) for k, v in (split.get("amounts") or {}).items() if int(v) != 0}
        if sum(amounts.values()) != total:
            diff = total - sum(amounts.values())
            raise LedgerError(
                f"Amounts add up to {fmt(sum(amounts.values()))}, not {fmt(total)} "
                f"({fmt(abs(diff))} {'left to assign' if diff > 0 else 'too much'})"
            )
        return amounts
    if mode == "items":
        if not items:
            raise LedgerError("Add at least one line item")
        per_member: Dict[str, int] = {}
        for item in items:
            members = list(dict.fromkeys(item.get("members") or []))
            if not members:
                raise LedgerError(f"Line item '{item.get('name', '?')}' isn't assigned to anyone")
            for member, cents in allocate(int(item["amount"]), {m: 1 for m in members}).items():
                per_member[member] = per_member.get(member, 0) + cents
        item_sum = sum(per_member.values())
        diff = total - item_sum
        if diff:
            if item_sum == 0:
                raise LedgerError("Line items add up to zero")
            weights = {m: abs(v) for m, v in per_member.items() if v}
            for member, cents in allocate(diff, weights).items():
                per_member[member] += cents
        return {m: v for m, v in per_member.items() if v != 0}
    raise LedgerError(f"Unknown split mode {mode!r}")


def fmt(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) / 100:,.2f}"


# ---------------------------------------------------------------------------
# Dates for recurring costs
# ---------------------------------------------------------------------------


def add_months(start: date, months: int) -> date:
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def occurrence(start: date, frequency: str, index: int) -> date:
    """Date of the ``index``-th occurrence (0 = start date).

    Always computed from the start date so monthly bills on the 31st land on
    the last day of short months without drifting to the 28th forever.
    """
    if frequency == "weekly":
        return start + timedelta(weeks=index)
    if frequency == "fortnightly":
        return start + timedelta(weeks=2 * index)
    if frequency == "monthly":
        return add_months(start, index)
    if frequency == "quarterly":
        return add_months(start, 3 * index)
    if frequency == "yearly":
        return add_months(start, 12 * index)
    raise LedgerError(f"Unknown frequency {frequency!r}")


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------


def empty_data() -> Dict[str, Any]:
    return {
        "members": {},
        "expenses": {},
        "payments": {},
        "recurring": {},
        "transactions": {},
    }


class Ledger:
    """In-memory ledger. ``data`` is a plain JSON-serialisable dict."""

    def __init__(self, data: Optional[Dict[str, Any]] = None) -> None:
        self.data = empty_data()
        if data:
            for key in self.data:
                self.data[key].update(data.get(key) or {})

    # -- members ----------------------------------------------------------

    @property
    def members(self) -> Dict[str, dict]:
        return self.data["members"]

    def is_account(self, member_id: Optional[str]) -> bool:
        """True for a shared bank account (pays/receives money, never has a share)."""
        return self.members.get(member_id or "", {}).get("kind") == KIND_ACCOUNT

    def active_member_ids(self) -> List[str]:
        """Active *people* - the default set to split costs between."""
        return [
            m["id"] for m in self.members.values()
            if m.get("active", True) and m.get("kind", KIND_PERSON) == KIND_PERSON
        ]

    def _check_no_account_shares(self, member_ids: Iterable[str]) -> None:
        for mid in member_ids:
            if self.is_account(mid):
                raise LedgerError(
                    f"{self.members[mid]['name']} is a shared account, so it can pay for things "
                    "or receive money but can't take a share of a cost"
                )

    def member_for_user(self, user_id: Optional[str]) -> Optional[str]:
        if not user_id:
            return None
        for member in self.members.values():
            if member.get("user_id") == user_id:
                return member["id"]
        return None

    def find_member(self, ref: str) -> str:
        """Resolve a member by id or (case-insensitive) name."""
        if ref in self.members:
            return ref
        for member in self.members.values():
            if member["name"].strip().lower() == str(ref).strip().lower():
                return member["id"]
        raise LedgerError(f"Unknown member {ref!r}")

    def save_member(self, name: str, user_id: Optional[str] = None, member_id: Optional[str] = None, active: bool = True, kind: Optional[str] = None) -> dict:
        name = (name or "").strip()
        if not name:
            raise LedgerError("Name is required")
        if kind is None:
            kind = self.members.get(member_id or "", {}).get("kind", KIND_PERSON)
        if kind not in (KIND_PERSON, KIND_ACCOUNT):
            raise LedgerError(f"Unknown member kind {kind!r}")
        if kind == KIND_ACCOUNT and user_id:
            raise LedgerError("A shared account can't be linked to a Home Assistant user")
        for other in self.members.values():
            if other["id"] != member_id and other["name"].lower() == name.lower():
                raise LedgerError(f"There is already someone called {name}")
            if user_id and other["id"] != member_id and other.get("user_id") == user_id:
                raise LedgerError(f"That Home Assistant user is already linked to {other['name']}")
        if member_id and member_id not in self.members:
            raise LedgerError("Unknown member")
        member_id = member_id or new_id()
        if member_id in self.members and self.members[member_id].get("kind", KIND_PERSON) != kind and self._member_in_use(member_id):
            raise LedgerError("Can't change between person and account once there's history")
        member = {"id": member_id, "name": name, "user_id": user_id or None, "active": bool(active), "kind": kind}
        self.members[member_id] = member
        return member

    def _member_in_use(self, member_id: str) -> bool:
        for exp in self.data["expenses"].values():
            if exp["payer"] == member_id or member_id in exp.get("shares", {}):
                return True
        for pay in self.data["payments"].values():
            if member_id in (pay["from"], pay["to"]):
                return True
        for rec in self.data["recurring"].values():
            if rec["payer"] == member_id or member_id in _split_members(rec["split"]):
                return True
        return any(tx["account"] == member_id for tx in self.data["transactions"].values())

    def delete_member(self, member_id: str) -> str:
        """Delete a member, or deactivate them if they have history.

        Returns "deleted" or "deactivated".
        """
        if member_id not in self.members:
            raise LedgerError("Unknown member")
        if self._member_in_use(member_id):
            self.members[member_id]["active"] = False
            return "deactivated"
        del self.members[member_id]
        return "deleted"

    def _check_members(self, ids: Iterable[str]) -> None:
        for mid in ids:
            if mid not in self.members:
                raise LedgerError(f"Unknown member {mid!r}")

    # -- expenses ---------------------------------------------------------

    def save_expense(self, payload: Dict[str, Any], created_by: Optional[str] = None) -> dict:
        """Create or update an expense from a frontend payload.

        Money values in ``payload`` are in cents.
        """
        expense_id = payload.get("id")
        existing = self.data["expenses"].get(expense_id) if expense_id else None
        if expense_id and existing is None:
            raise LedgerError("Unknown expense")

        title = (payload.get("title") or "").strip()
        if not title:
            raise LedgerError("Give the expense a name")
        payer = payload.get("payer")
        self._check_members([payer])
        total = int(payload.get("total") or 0)
        status = payload.get("status") or EXPENSE_ACTIVE
        split = _clean_split(payload.get("split") or {"mode": "equal", "members": self.active_member_ids()})
        items = _clean_items(payload.get("items") or []) if split["mode"] == "items" else []

        if status == EXPENSE_DRAFT and total == 0:
            shares: Dict[str, int] = {}
        else:
            if total == 0:
                raise LedgerError("Enter the total amount")
            shares = compute_shares(total, split, items)
            self._check_no_account_shares(shares)
            self._check_members(shares)
            status = EXPENSE_ACTIVE

        tx_id = payload.get("transaction_id") or (existing or {}).get("transaction_id")
        if tx_id and tx_id not in self.data["transactions"]:
            raise LedgerError("Unknown bank transaction")

        expense = dict(existing or {})
        expense.update(
            {
                "id": expense_id or new_id(),
                "title": title,
                "date": parse_date(payload.get("date") or date.today()).isoformat(),
                "payer": payer,
                "total": total,
                "split": split,
                "items": items,
                "shares": shares,
                "status": status,
                "category": (payload.get("category") or "").strip(),
                "notes": (payload.get("notes") or "").strip(),
                "receipt": payload.get("receipt") or None,
                "transaction_id": tx_id,
                "recurring_id": (existing or {}).get("recurring_id") or payload.get("recurring_id"),
            }
        )
        if not existing:
            expense["created_by"] = created_by
            expense["created_at"] = datetime.now().isoformat(timespec="seconds")
        self.data["expenses"][expense["id"]] = expense
        if tx_id:
            self._link_transaction(tx_id, TX_EXPENSE, expense["id"])
        return expense

    def delete_expense(self, expense_id: str) -> dict:
        expense = self.data["expenses"].pop(expense_id, None)
        if expense is None:
            raise LedgerError("Unknown expense")
        if expense.get("transaction_id"):
            self._unlink_transaction(expense["transaction_id"])
        return expense

    # -- payments ---------------------------------------------------------

    def add_payment(self, from_id: str, to_id: str, amount: int, pay_date: Any = None, note: str = "", created_by: Optional[str] = None, status: str = PAYMENT_PENDING) -> dict:
        self._check_members([from_id, to_id])
        if from_id == to_id:
            raise LedgerError("Payer and recipient must be different people")
        if amount <= 0:
            raise LedgerError("Payment amount must be positive")
        payment = {
            "id": new_id(),
            "from": from_id,
            "to": to_id,
            "amount": int(amount),
            "date": parse_date(pay_date or date.today()).isoformat(),
            "note": (note or "").strip(),
            "status": status,
            "transaction_ids": [],
            "created_by": created_by,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "confirmed_by": None,
        }
        # Money paid into a shared flat account doesn't need anyone to confirm it.
        if status == PAYMENT_PENDING and self.is_account(to_id):
            payment["status"] = PAYMENT_CONFIRMED
            payment["confirmed_by"] = AUTO_CONFIRMED
        self.data["payments"][payment["id"]] = payment
        return payment

    def confirm_payment(self, payment_id: str, confirmed_by: Optional[str] = None) -> dict:
        payment = self._payment(payment_id)
        if payment["status"] == PAYMENT_PENDING:
            payment["status"] = PAYMENT_CONFIRMED
            payment["confirmed_by"] = confirmed_by
        return payment

    def delete_payment(self, payment_id: str) -> dict:
        payment = self._payment(payment_id)
        for tx_id in payment.get("transaction_ids", []):
            self._unlink_transaction(tx_id, touch_owner=False)
        del self.data["payments"][payment_id]
        return payment

    def _payment(self, payment_id: str) -> dict:
        try:
            return self.data["payments"][payment_id]
        except KeyError as err:
            raise LedgerError("Unknown payment") from err

    # -- balances ---------------------------------------------------------

    def balances(self) -> Dict[str, Dict[str, int]]:
        """Per member: ``settled`` (confirmed payments only), ``pending_out``,
        ``pending_in`` and ``projected`` (as if pending payments arrive).

        Positive = the flat owes them money; negative = they owe the flat.
        """
        result = {
            mid: {"paid": 0, "share": 0, "settled": 0, "pending_out": 0, "pending_in": 0, "projected": 0}
            for mid in self.members
        }
        for exp in self.data["expenses"].values():
            if exp.get("status") != EXPENSE_ACTIVE:
                continue
            result[exp["payer"]]["paid"] += exp["total"]
            for mid, cents in exp["shares"].items():
                result[mid]["share"] += cents
        for mid, row in result.items():
            row["settled"] = row["paid"] - row["share"]
        for pay in self.data["payments"].values():
            if pay["status"] in SETTLED_PAYMENT_STATES:
                result[pay["from"]]["settled"] += pay["amount"]
                result[pay["to"]]["settled"] -= pay["amount"]
            else:
                result[pay["from"]]["pending_out"] += pay["amount"]
                result[pay["to"]]["pending_in"] += pay["amount"]
        for row in result.values():
            row["projected"] = row["settled"] + row["pending_out"] - row["pending_in"]
        return result

    def settlements(self) -> List[Dict[str, Any]]:
        """Suggested transfers that would square everyone up.

        Based on projected balances, so a payment someone has already marked
        as sent isn't suggested again while it waits for confirmation.
        """
        bal = {mid: row["projected"] for mid, row in self.balances().items()}
        debtors = sorted(([m, -v] for m, v in bal.items() if v < 0), key=lambda x: -x[1])
        creditors = sorted(([m, v] for m, v in bal.items() if v > 0), key=lambda x: -x[1])
        transfers = []
        i = j = 0
        while i < len(debtors) and j < len(creditors):
            amount = min(debtors[i][1], creditors[j][1])
            if amount > 0:
                transfers.append({"from": debtors[i][0], "to": creditors[j][0], "amount": amount})
            debtors[i][1] -= amount
            creditors[j][1] -= amount
            if debtors[i][1] == 0:
                i += 1
            if creditors[j][1] == 0:
                j += 1
        return transfers

    # -- recurring --------------------------------------------------------

    def save_recurring(self, payload: Dict[str, Any]) -> dict:
        rec_id = payload.get("id")
        existing = self.data["recurring"].get(rec_id) if rec_id else None
        if rec_id and existing is None:
            raise LedgerError("Unknown recurring cost")
        title = (payload.get("title") or "").strip()
        if not title:
            raise LedgerError("Give the recurring cost a name")
        frequency = payload.get("frequency") or "monthly"
        if frequency not in FREQUENCIES:
            raise LedgerError(f"Unknown frequency {frequency!r}")
        payer = payload.get("payer")
        self._check_members([payer])
        amount = int(payload.get("amount") or 0)
        split = _clean_split(payload.get("split") or {"mode": "equal", "members": self.active_member_ids()})
        if split["mode"] == "items":
            raise LedgerError("Recurring costs can't use line items")
        if amount:
            self._check_members(compute_shares(amount, split))
            self._check_no_account_shares(compute_shares(amount, split))
        else:
            self._check_members(_split_members(split))
            self._check_no_account_shares(_split_members(split))
        start = parse_date(payload.get("start_date") or date.today())
        end = payload.get("end_date")
        end = parse_date(end).isoformat() if end else None

        rec = dict(existing or {})
        restarted = not existing or existing.get("start_date") != start.isoformat() or existing.get("frequency") != frequency
        rec.update(
            {
                "id": rec_id or new_id(),
                "title": title,
                "amount": amount,  # 0 = varies; creates a draft to fill in
                "payer": payer,
                "split": split,
                "frequency": frequency,
                "start_date": start.isoformat(),
                "end_date": end,
                "active": bool(payload.get("active", True)),
                "category": (payload.get("category") or "").strip(),
            }
        )
        if restarted:
            rec["next_index"] = 0
            if existing:
                # Don't regenerate occurrences that already exist.
                today = date.today()
                while occurrence(start, frequency, rec["next_index"]) <= today and self._has_occurrence(rec["id"], occurrence(start, frequency, rec["next_index"])):
                    rec["next_index"] += 1
        rec["next_date"] = occurrence(start, frequency, rec["next_index"]).isoformat()
        self.data["recurring"][rec["id"]] = rec
        return rec

    def _has_occurrence(self, rec_id: str, when: date) -> bool:
        return any(
            e.get("recurring_id") == rec_id and e["date"] == when.isoformat()
            for e in self.data["expenses"].values()
        )

    def delete_recurring(self, rec_id: str) -> None:
        if self.data["recurring"].pop(rec_id, None) is None:
            raise LedgerError("Unknown recurring cost")

    def run_recurring(self, today: Optional[date] = None) -> List[dict]:
        """Create expenses for every recurring cost that has fallen due."""
        today = today or date.today()
        created = []
        for rec in self.data["recurring"].values():
            if not rec.get("active", True):
                continue
            start = parse_date(rec["start_date"])
            end = parse_date(rec["end_date"]) if rec.get("end_date") else None
            made = 0
            while made < MAX_RECURRING_CATCHUP:
                when = occurrence(start, rec["frequency"], rec["next_index"])
                if when > today or (end and when > end):
                    break
                created.append(self._create_from_recurring(rec, when))
                rec["next_index"] += 1
                made += 1
            rec["next_date"] = occurrence(start, rec["frequency"], rec["next_index"]).isoformat()
            if end and parse_date(rec["next_date"]) > end:
                rec["next_date"] = None
        return created

    def _create_from_recurring(self, rec: dict, when: date) -> dict:
        amount = rec.get("amount") or 0
        payload = {
            "title": rec["title"],
            "date": when.isoformat(),
            "payer": rec["payer"],
            "total": amount,
            "split": rec["split"],
            "category": rec.get("category", ""),
            "recurring_id": rec["id"],
            "status": EXPENSE_ACTIVE if amount else EXPENSE_DRAFT,
        }
        if amount:
            # Drop members who have since been deactivated from equal splits.
            split = dict(rec["split"])
            if split["mode"] == "equal":
                split["members"] = [m for m in split["members"] if self.members.get(m, {}).get("active", True)]
            payload["split"] = split
        return self.save_expense(payload, created_by="recurring")

    # -- bank transactions -----------------------------------------------

    def add_transactions(self, account: str, rows: List[Dict[str, Any]]) -> Dict[str, int]:
        """Add parsed statement rows for ``account`` (a member id). Dedupes."""
        self._check_members([account])
        added = dupes = 0
        for row in rows:
            tx_id = f"{account}:{row['key']}"
            if tx_id in self.data["transactions"]:
                dupes += 1
                continue
            self.data["transactions"][tx_id] = {
                "id": tx_id,
                "account": account,
                "date": row["date"],
                "description": row["description"],
                "amount": int(row["amount"]),
                "status": TX_NEW,
                "link": None,
            }
            added += 1
        return {"added": added, "duplicates": dupes}

    def _tx(self, tx_id: str) -> dict:
        try:
            return self.data["transactions"][tx_id]
        except KeyError as err:
            raise LedgerError("Unknown bank transaction") from err

    def _link_transaction(self, tx_id: str, status: str, link: str) -> None:
        tx = self._tx(tx_id)
        if tx["status"] in (TX_EXPENSE, TX_PAYMENT) and tx["link"] != link:
            raise LedgerError("That bank transaction is already matched to something else")
        tx["status"] = status
        tx["link"] = link

    def _unlink_transaction(self, tx_id: str, touch_owner: bool = True) -> None:
        tx = self.data["transactions"].get(tx_id)
        if not tx:
            return
        if touch_owner and tx["status"] == TX_PAYMENT and tx["link"] in self.data["payments"]:
            pay = self.data["payments"][tx["link"]]
            pay["transaction_ids"] = [t for t in pay["transaction_ids"] if t != tx_id]
            if not pay["transaction_ids"] and pay["status"] == PAYMENT_RECONCILED:
                pay["status"] = PAYMENT_CONFIRMED if pay.get("confirmed_by") else PAYMENT_PENDING
        if touch_owner and tx["status"] == TX_EXPENSE and tx["link"] in self.data["expenses"]:
            self.data["expenses"][tx["link"]]["transaction_id"] = None
        tx["status"] = TX_NEW
        tx["link"] = None

    def set_transaction_ignored(self, tx_id: str, ignored: bool) -> dict:
        tx = self._tx(tx_id)
        if ignored:
            if tx["status"] != TX_NEW:
                raise LedgerError("Unmatch the transaction before ignoring it")
            tx["status"] = TX_IGNORED
        elif tx["status"] == TX_IGNORED:
            tx["status"] = TX_NEW
        return tx

    def clear_transactions(self, account: str) -> int:
        """Forget an account's unmatched/ignored transactions (privacy clean-up)."""
        doomed = [
            t["id"] for t in self.data["transactions"].values()
            if t["account"] == account and t["status"] in (TX_NEW, TX_IGNORED)
        ]
        for tx_id in doomed:
            del self.data["transactions"][tx_id]
        return len(doomed)

    def unlink_transaction(self, tx_id: str) -> dict:
        self._unlink_transaction(tx_id)
        return self._tx(tx_id)

    def reconcile(self, payment_id: str, tx_id: str) -> dict:
        """Match a payment against a bank transaction (either side's statement)."""
        payment = self._payment(payment_id)
        tx = self._tx(tx_id)
        if abs(tx["amount"]) != payment["amount"]:
            raise LedgerError("The transaction amount doesn't match the payment")
        if tx["account"] == payment["from"] and tx["amount"] > 0 or tx["account"] == payment["to"] and tx["amount"] < 0:
            raise LedgerError("That transaction goes the wrong direction for this payment")
        if tx["account"] not in (payment["from"], payment["to"]):
            raise LedgerError("That transaction is from someone else's statement")
        self._link_transaction(tx_id, TX_PAYMENT, payment_id)
        if tx_id not in payment["transaction_ids"]:
            payment["transaction_ids"].append(tx_id)
        payment["status"] = PAYMENT_RECONCILED
        return payment

    def payment_from_transaction(self, tx_id: str, other: str, created_by: Optional[str] = None) -> dict:
        """Record a bank transfer as a payment between the account owner and ``other``."""
        tx = self._tx(tx_id)
        if tx["status"] != TX_NEW:
            raise LedgerError("That transaction is already handled")
        if tx["amount"] < 0:
            from_id, to_id = tx["account"], other
        else:
            from_id, to_id = other, tx["account"]
        payment = self.add_payment(from_id, to_id, abs(tx["amount"]), tx["date"], tx["description"], created_by)
        return self.reconcile(payment["id"], tx_id)

    def suggestions(self) -> Dict[str, List[str]]:
        """For each unmatched transaction, payments it could plausibly be.

        A debit on the payer's statement or a credit on the recipient's
        statement, same amount, within a week of the payment date.
        """
        result: Dict[str, List[str]] = {}
        open_payments = [p for p in self.data["payments"].values()]
        for tx in self.data["transactions"].values():
            if tx["status"] != TX_NEW:
                continue
            tx_date = parse_date(tx["date"])
            matches = []
            for pay in open_payments:
                if pay["amount"] != abs(tx["amount"]):
                    continue
                side_ok = (tx["amount"] < 0 and pay["from"] == tx["account"]) or (tx["amount"] > 0 and pay["to"] == tx["account"])
                if not side_ok:
                    continue
                if any(self.data["transactions"].get(t, {}).get("account") == tx["account"] for t in pay["transaction_ids"]):
                    continue  # this side already reconciled
                if abs((parse_date(pay["date"]) - tx_date).days) <= MATCH_WINDOW_DAYS:
                    matches.append(pay["id"])
            if matches:
                result[tx["id"]] = matches
        return result


def _split_members(split: Dict[str, Any]) -> List[str]:
    mode = split.get("mode")
    if mode == "equal":
        return list(split.get("members") or [])
    if mode == "shares":
        return list((split.get("weights") or {}).keys())
    if mode == "exact":
        return list((split.get("amounts") or {}).keys())
    return []


def _clean_split(split: Dict[str, Any]) -> Dict[str, Any]:
    mode = split.get("mode", "equal")
    if mode not in SPLIT_MODES:
        raise LedgerError(f"Unknown split mode {mode!r}")
    if mode == "equal":
        return {"mode": mode, "members": list(dict.fromkeys(split.get("members") or []))}
    if mode == "shares":
        return {"mode": mode, "weights": {k: float(v) for k, v in (split.get("weights") or {}).items() if float(v or 0) > 0}}
    if mode == "exact":
        return {"mode": mode, "amounts": {k: int(v) for k, v in (split.get("amounts") or {}).items() if int(v or 0) != 0}}
    return {"mode": "items"}


def _clean_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    cleaned = []
    for item in items:
        cleaned.append(
            {
                "name": (item.get("name") or "").strip() or "Item",
                "amount": int(item.get("amount") or 0),
                "members": list(dict.fromkeys(item.get("members") or [])),
            }
        )
    return cleaned
