"""Websocket API used by the Flat Split panel.

Every mutating command replies with the full (per-user) state, so the panel
just re-renders from the response.

Permissions:
  * Admins can do everything except see/import other flatmates' bank
    statements when that flatmate has their own Home Assistant login.
  * Flatmates linked to a HA user can add/edit expenses and recurring costs,
    record payments they're part of, and confirm payments made *to* them.
  * Bank transactions are only visible to the account owner. A shared flat
    account's transactions are visible to every flatmate.
  * Anyone in the flat can record money going into or out of a shared flat
    account. Money paid into it is confirmed automatically.
"""

from __future__ import annotations

import functools
from typing import Any, Awaitable, Callable

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import EVENT_PAYMENT_ADDED, EVENT_PAYMENT_CONFIRMED, RECEIPT_FOLDER
from .hub import FlatSplit, get_hub
from .ledger import PAYMENT_PENDING, LedgerError, compute_shares
from .receipt_text import ReceiptParseError
from .statements import StatementError, parse_statement


class NotAllowed(Exception):
    """User may not do this."""


Handler = Callable[[HomeAssistant, FlatSplit, websocket_api.ActiveConnection, dict], Awaitable[Any]]


def _handle(func: Handler):
    @functools.wraps(func)
    async def wrapper(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
        hub = get_hub(hass)
        if hub is None:
            connection.send_error(msg["id"], "not_loaded", "Flat Split isn't set up")
            return
        try:
            result = await func(hass, hub, connection, msg)
        except NotAllowed as err:
            connection.send_error(msg["id"], "unauthorized", str(err) or "You can't do that")
            return
        except (LedgerError, StatementError, ReceiptParseError) as err:
            connection.send_error(msg["id"], "invalid", str(err))
            return
        except HomeAssistantError as err:
            connection.send_error(msg["id"], "failed", str(err))
            return
        connection.send_result(msg["id"], result)

    return wrapper


def _command(schema: dict):
    """websocket_command + async_response + our error handling in one."""

    def decorator(func: Handler):
        return websocket_api.websocket_command(schema)(websocket_api.async_response(_handle(func)))

    return decorator


# -- permission helpers --------------------------------------------------------


def _me(hub: FlatSplit, connection) -> str | None:
    return hub.ledger.member_for_user(connection.user.id)


def _require_member(hub: FlatSplit, connection) -> str | None:
    me = _me(hub, connection)
    if not connection.user.is_admin and me is None:
        raise NotAllowed("Ask an admin to link your Home Assistant user to a flatmate first")
    return me


def _require_admin(connection) -> None:
    if not connection.user.is_admin:
        raise NotAllowed("Only Home Assistant admins can do that")


def _visible_accounts(hub: FlatSplit, connection) -> set[str]:
    me = _me(hub, connection)
    accounts = {me} if me else set()
    if me or connection.user.is_admin:
        accounts |= {m["id"] for m in hub.ledger.members.values() if hub.ledger.is_account(m["id"])}
    if connection.user.is_admin:
        accounts |= {m["id"] for m in hub.ledger.members.values() if not m.get("user_id")}
    return accounts


def _require_account(hub: FlatSplit, connection, account: str) -> None:
    if account not in _visible_accounts(hub, connection):
        raise NotAllowed("You can only manage your own bank statements")


def _tx_account(hub: FlatSplit, tx_id: str) -> str:
    tx = hub.ledger.data["transactions"].get(tx_id)
    if not tx:
        raise LedgerError("Unknown bank transaction")
    return tx["account"]


# -- state -----------------------------------------------------------------------


def _state(hub: FlatSplit, connection) -> dict:
    led = hub.ledger
    accounts = _visible_accounts(hub, connection)
    transactions = sorted(
        (t for t in led.data["transactions"].values() if t["account"] in accounts),
        key=lambda t: (t["date"], t["id"]),
        reverse=True,
    )
    visible_tx = {t["id"] for t in transactions}
    return {
        "currency": hub.currency,
        "date_format": hub.date_format,
        "ai_available": hub.ai_available,
        "me": _me(hub, connection),
        "is_admin": connection.user.is_admin,
        "statement_accounts": sorted(accounts),
        "members": list(led.members.values()),
        "expenses": sorted(led.data["expenses"].values(), key=lambda e: (e["date"], e.get("created_at") or ""), reverse=True),
        "payments": sorted(led.data["payments"].values(), key=lambda p: (p["date"], p["created_at"]), reverse=True),
        "recurring": sorted(led.data["recurring"].values(), key=lambda r: r["title"].lower()),
        "transactions": transactions,
        "suggestions": {k: v for k, v in led.suggestions().items() if k in visible_tx},
        "balances": led.balances(),
        "settlements": led.settlements(),
    }


def _changed(hub: FlatSplit, connection) -> dict:
    hub.changed()
    return _state(hub, connection)


@_command({vol.Required("type"): "flatsplit/state"})
async def ws_state(hass, hub, connection, msg):
    return _state(hub, connection)


@_command({vol.Required("type"): "flatsplit/users"})
async def ws_users(hass, hub, connection, msg):
    _require_admin(connection)
    users = await hass.auth.async_get_users()
    return [
        {"id": u.id, "name": u.name, "is_admin": u.is_admin}
        for u in users
        if u.is_active and not u.system_generated
    ]


# -- members ----------------------------------------------------------------------


@_command(
    {
        vol.Required("type"): "flatsplit/member/save",
        vol.Optional("member_id"): vol.Any(str, None),
        vol.Required("name"): str,
        vol.Optional("user_id"): vol.Any(str, None),
        vol.Optional("active", default=True): bool,
        vol.Optional("kind"): vol.In(["person", "account"]),
    }
)
async def ws_member_save(hass, hub, connection, msg):
    _require_admin(connection)
    hub.ledger.save_member(msg["name"], msg.get("user_id"), msg.get("member_id"), msg["active"], msg.get("kind"))
    return _changed(hub, connection)


@_command({vol.Required("type"): "flatsplit/member/delete", vol.Required("member_id"): str})
async def ws_member_delete(hass, hub, connection, msg):
    _require_admin(connection)
    hub.ledger.delete_member(msg["member_id"])
    return _changed(hub, connection)


# -- expenses ---------------------------------------------------------------------


@_command({vol.Required("type"): "flatsplit/expense/preview", vol.Required("expense"): dict})
async def ws_expense_preview(hass, hub, connection, msg):
    exp = msg["expense"]
    try:
        shares = compute_shares(int(exp.get("total") or 0), exp.get("split") or {}, exp.get("items") or [])
    except (LedgerError, ValueError, TypeError, KeyError) as err:
        return {"ok": False, "error": str(err)}
    return {"ok": True, "shares": shares}


@_command({vol.Required("type"): "flatsplit/expense/save", vol.Required("expense"): dict})
async def ws_expense_save(hass, hub, connection, msg):
    _require_member(hub, connection)
    payload = msg["expense"]
    if payload.get("transaction_id"):
        _require_account(hub, connection, _tx_account(hub, payload["transaction_id"]))
    is_new = not payload.get("id")
    was_draft = not is_new and hub.ledger.data["expenses"].get(payload["id"], {}).get("status") == "draft"
    old_receipt = None if is_new else hub.ledger.data["expenses"].get(payload["id"], {}).get("receipt")
    expense = hub.ledger.save_expense(payload, created_by=connection.user.id)
    if old_receipt and (expense.get("receipt") or {}).get("id") != old_receipt.get("id"):
        await hub.async_delete_receipt(old_receipt)
    if is_new or (was_draft and expense["status"] == "active"):
        hub.fire_expense_added(expense)
    return _changed(hub, connection)


@_command({vol.Required("type"): "flatsplit/expense/delete", vol.Required("expense_id"): str})
async def ws_expense_delete(hass, hub, connection, msg):
    _require_member(hub, connection)
    expense = hub.ledger.delete_expense(msg["expense_id"])
    await hub.async_delete_receipt(expense.get("receipt"))
    return _changed(hub, connection)


@_command(
    {
        vol.Required("type"): "flatsplit/receipt/read",
        vol.Required("receipt"): {vol.Required("id"): str, vol.Required("type"): str},
    }
)
async def ws_receipt_read(hass, hub, connection, msg):
    _require_member(hub, connection)
    rid = msg["receipt"]["id"]
    if not rid.startswith("media-source://media_source/") or f"/{RECEIPT_FOLDER}/" not in rid:
        raise LedgerError("Unknown receipt")
    return await hub.async_read_receipt(msg["receipt"])


@_command({vol.Required("type"): "flatsplit/receipt/discard", vol.Required("receipt"): dict})
async def ws_receipt_discard(hass, hub, connection, msg):
    """Delete an uploaded receipt that never got saved on an expense."""
    _require_member(hub, connection)
    await hub.async_delete_receipt(msg["receipt"])
    return None


# -- payments ---------------------------------------------------------------------


@_command(
    {
        vol.Required("type"): "flatsplit/payment/add",
        vol.Required("from"): str,
        vol.Required("to"): str,
        vol.Required("amount"): int,
        vol.Optional("date"): vol.Any(str, None),
        vol.Optional("note", default=""): str,
    }
)
async def ws_payment_add(hass, hub, connection, msg):
    me = _require_member(hub, connection)
    involves_account = hub.ledger.is_account(msg["from"]) or hub.ledger.is_account(msg["to"])
    if not connection.user.is_admin and me not in (msg["from"], msg["to"]) and not involves_account:
        raise NotAllowed("You can only record payments you sent or received")
    payment = hub.ledger.add_payment(msg["from"], msg["to"], msg["amount"], msg.get("date"), msg["note"], connection.user.id)
    # If the recipient records it themselves, it's already confirmed.
    if me and me == msg["to"]:
        hub.ledger.confirm_payment(payment["id"], connection.user.id)
    hass.bus.async_fire(
        EVENT_PAYMENT_ADDED,
        {"id": payment["id"], "from": hub.name(payment["from"]), "to": hub.name(payment["to"]),
         "amount": payment["amount"] / 100, "currency": hub.currency, "status": payment["status"]},
    )
    return _changed(hub, connection)


@_command({vol.Required("type"): "flatsplit/payment/confirm", vol.Required("payment_id"): str})
async def ws_payment_confirm(hass, hub, connection, msg):
    me = _require_member(hub, connection)
    payment = hub.ledger.data["payments"].get(msg["payment_id"])
    if payment and not connection.user.is_admin:
        to_shared = hub.ledger.is_account(payment["to"])
        if to_shared and payment["from"] == me:
            raise NotAllowed("Someone else in the flat needs to confirm your payment into the flat account")
        if not to_shared and payment["to"] != me:
            raise NotAllowed("Only the person who received the money can confirm it")
    was_pending = payment and payment["status"] == PAYMENT_PENDING
    payment = hub.ledger.confirm_payment(msg["payment_id"], connection.user.id)
    if was_pending:
        hass.bus.async_fire(
            EVENT_PAYMENT_CONFIRMED,
            {"id": payment["id"], "from": hub.name(payment["from"]), "to": hub.name(payment["to"]),
             "amount": payment["amount"] / 100, "currency": hub.currency},
        )
    return _changed(hub, connection)


@_command({vol.Required("type"): "flatsplit/payment/delete", vol.Required("payment_id"): str})
async def ws_payment_delete(hass, hub, connection, msg):
    me = _require_member(hub, connection)
    payment = hub.ledger.data["payments"].get(msg["payment_id"])
    if (
        payment
        and not connection.user.is_admin
        and me not in (payment["from"], payment["to"])
        and not (hub.ledger.is_account(payment["from"]) or hub.ledger.is_account(payment["to"]))
    ):
        raise NotAllowed("You can only delete payments you were part of")
    hub.ledger.delete_payment(msg["payment_id"])
    return _changed(hub, connection)


# -- recurring --------------------------------------------------------------------


@_command({vol.Required("type"): "flatsplit/recurring/save", vol.Required("recurring"): dict})
async def ws_recurring_save(hass, hub, connection, msg):
    _require_member(hub, connection)
    hub.ledger.save_recurring(msg["recurring"])
    hub.run_recurring()
    return _changed(hub, connection)


@_command({vol.Required("type"): "flatsplit/recurring/delete", vol.Required("recurring_id"): str})
async def ws_recurring_delete(hass, hub, connection, msg):
    _require_member(hub, connection)
    hub.ledger.delete_recurring(msg["recurring_id"])
    return _changed(hub, connection)


# -- bank statements ----------------------------------------------------------------


@_command(
    {
        vol.Required("type"): "flatsplit/statement/import",
        vol.Required("account"): str,
        vol.Required("content"): str,
        vol.Optional("filename", default=""): str,
        vol.Optional("date_format"): vol.In(["auto", "DMY", "MDY"]),
    }
)
async def ws_statement_import(hass, hub, connection, msg):
    _require_account(hub, connection, msg["account"])
    rows = parse_statement(msg["content"], msg["filename"], msg.get("date_format") or hub.date_format)
    result = hub.ledger.add_transactions(msg["account"], rows)
    state = _changed(hub, connection)
    state["import_result"] = result
    return state


@_command({vol.Required("type"): "flatsplit/transaction/ignore", vol.Required("transaction_id"): str, vol.Required("ignored"): bool})
async def ws_tx_ignore(hass, hub, connection, msg):
    _require_account(hub, connection, _tx_account(hub, msg["transaction_id"]))
    hub.ledger.set_transaction_ignored(msg["transaction_id"], msg["ignored"])
    return _changed(hub, connection)


@_command({vol.Required("type"): "flatsplit/transaction/unlink", vol.Required("transaction_id"): str})
async def ws_tx_unlink(hass, hub, connection, msg):
    _require_account(hub, connection, _tx_account(hub, msg["transaction_id"]))
    hub.ledger.unlink_transaction(msg["transaction_id"])
    return _changed(hub, connection)


@_command(
    {
        vol.Required("type"): "flatsplit/transaction/reconcile",
        vol.Required("transaction_id"): str,
        vol.Required("payment_id"): str,
    }
)
async def ws_tx_reconcile(hass, hub, connection, msg):
    _require_account(hub, connection, _tx_account(hub, msg["transaction_id"]))
    hub.ledger.reconcile(msg["payment_id"], msg["transaction_id"])
    return _changed(hub, connection)


@_command(
    {
        vol.Required("type"): "flatsplit/transaction/to_payment",
        vol.Required("transaction_id"): str,
        vol.Required("other"): str,
    }
)
async def ws_tx_to_payment(hass, hub, connection, msg):
    _require_account(hub, connection, _tx_account(hub, msg["transaction_id"]))
    payment = hub.ledger.payment_from_transaction(msg["transaction_id"], msg["other"], connection.user.id)
    hass.bus.async_fire(
        EVENT_PAYMENT_ADDED,
        {"id": payment["id"], "from": hub.name(payment["from"]), "to": hub.name(payment["to"]),
         "amount": payment["amount"] / 100, "currency": hub.currency, "status": payment["status"]},
    )
    return _changed(hub, connection)


@_command({vol.Required("type"): "flatsplit/transaction/clear", vol.Required("account"): str})
async def ws_tx_clear(hass, hub, connection, msg):
    _require_account(hub, connection, msg["account"])
    hub.ledger.clear_transactions(msg["account"])
    return _changed(hub, connection)


def async_register_websocket(hass: HomeAssistant) -> None:
    for handler in (
        ws_state, ws_users, ws_member_save, ws_member_delete,
        ws_expense_preview, ws_expense_save, ws_expense_delete,
        ws_receipt_read, ws_receipt_discard,
        ws_payment_add, ws_payment_confirm, ws_payment_delete,
        ws_recurring_save, ws_recurring_delete,
        ws_statement_import, ws_tx_ignore, ws_tx_unlink, ws_tx_reconcile, ws_tx_to_payment, ws_tx_clear,
    ):
        websocket_api.async_register_command(hass, handler)
