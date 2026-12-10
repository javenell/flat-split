"""Run the Flat Split panel in a normal browser without Home Assistant.

    python dev/dev_server.py   ->  http://localhost:8765

Fakes the websocket API with the real ledger code and some sample data, so
you can work on the UI. You're logged in as an admin linked to "Alex".
Receipt "AI reading" returns canned items.
"""

import json
import os
import sys
import uuid
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.join(ROOT, "..", "custom_components", "flatsplit")
sys.path.insert(0, PKG)

from ledger import Ledger, LedgerError, compute_shares  # noqa: E402
from statements import StatementError, parse_statement  # noqa: E402

MEDIA = os.path.join(ROOT, "media")
os.makedirs(MEDIA, exist_ok=True)

led = Ledger()
alex = led.save_member("Alex", user_id="dev-user")["id"]
bo = led.save_member("Bo", user_id="bo-user")["id"]
cam = led.save_member("Cam")["id"]
flat = led.save_member("Flat account", kind="account")["id"]
d = lambda n: (date.today() - timedelta(days=n)).isoformat()  # noqa: E731
led.save_expense({"title": "Groceries", "date": d(6), "payer": alex, "total": 8640,
                  "split": {"mode": "equal", "members": [alex, bo, cam]}})
led.save_expense({"title": "Takeaways", "date": d(3), "payer": bo, "total": 5400,
                  "split": {"mode": "items"}, "items": [
                      {"name": "Pizza", "amount": 2600, "members": [alex, bo]},
                      {"name": "Curry", "amount": 2400, "members": [cam]}]})
led.save_recurring({"title": "Internet", "payer": alex, "amount": 8999, "frequency": "monthly",
                    "start_date": d(40), "split": {"mode": "equal", "members": [alex, bo, cam]}})
led.save_recurring({"title": "Power", "payer": bo, "amount": 0, "frequency": "monthly",
                    "start_date": d(2), "split": {"mode": "equal", "members": [alex, bo, cam]}})
led.run_recurring()
led.save_recurring({"title": "Rent", "payer": flat, "amount": 120000, "frequency": "weekly",
                    "start_date": d(13), "split": {"mode": "equal", "members": [alex, bo, cam]}})
led.run_recurring()
led.add_payment(cam, alex, 2000, d(1), "bank transfer")
led.add_payment(bo, flat, 40000, d(0), "rent")


def state():
    accounts = {alex, cam, flat}  # me + unlinked members (admin) + shared account
    txs = sorted((t for t in led.data["transactions"].values() if t["account"] in accounts),
                 key=lambda t: (t["date"], t["id"]), reverse=True)
    vis = {t["id"] for t in txs}
    return {
        "currency": "NZD", "date_format": "auto", "ai_available": True, "me": alex, "is_admin": True,
        "statement_accounts": sorted(accounts),
        "members": list(led.members.values()),
        "expenses": sorted(led.data["expenses"].values(), key=lambda e: (e["date"], e.get("created_at") or ""), reverse=True),
        "payments": sorted(led.data["payments"].values(), key=lambda p: (p["date"], p["created_at"]), reverse=True),
        "recurring": sorted(led.data["recurring"].values(), key=lambda r: r["title"].lower()),
        "transactions": txs,
        "suggestions": {k: v for k, v in led.suggestions().items() if k in vis},
        "balances": led.balances(),
        "settlements": led.settlements(),
    }


def handle(msg):
    t = msg["type"]
    if t == "flatsplit/state":
        return state()
    if t == "flatsplit/users":
        return [{"id": "dev-user", "name": "Alex (HA)", "is_admin": True}, {"id": "bo-user", "name": "Bo (HA)", "is_admin": False},
                {"id": "cam-user", "name": "Cam (HA)", "is_admin": False}]
    if t == "media_source/resolve_media":
        return {"url": "/media/" + msg["media_content_id"].rsplit("/", 1)[-1], "mime_type": "image/jpeg"}
    if t == "flatsplit/expense/preview":
        e = msg["expense"]
        try:
            return {"ok": True, "shares": compute_shares(int(e.get("total") or 0), e.get("split") or {}, e.get("items") or [])}
        except (LedgerError, ValueError, KeyError, TypeError) as err:
            return {"ok": False, "error": str(err)}
    if t == "flatsplit/receipt/read":
        return {"merchant": "Fresh Mart", "date": d(0), "total": 4730, "item_sum": 4300, "items": [
            {"name": "Milk 2L", "amount": 420}, {"name": "Bread", "amount": 380}, {"name": "Beer 12pk", "amount": 2999},
            {"name": "Bananas", "amount": 601}, {"name": "Member discount", "amount": -100}]}
    if t == "flatsplit/receipt/discard":
        return None
    if t == "flatsplit/member/save":
        led.save_member(msg["name"], msg.get("user_id"), msg.get("member_id"), msg.get("active", True), msg.get("kind"))
    elif t == "flatsplit/member/delete":
        led.delete_member(msg["member_id"])
    elif t == "flatsplit/expense/save":
        led.save_expense(msg["expense"], "dev-user")
    elif t == "flatsplit/expense/delete":
        led.delete_expense(msg["expense_id"])
    elif t == "flatsplit/payment/add":
        p = led.add_payment(msg["from"], msg["to"], msg["amount"], msg.get("date"), msg.get("note", ""), "dev-user")
        if msg["to"] == alex:
            led.confirm_payment(p["id"], "dev-user")
    elif t == "flatsplit/payment/confirm":
        led.confirm_payment(msg["payment_id"], "dev-user")
    elif t == "flatsplit/payment/delete":
        led.delete_payment(msg["payment_id"])
    elif t == "flatsplit/recurring/save":
        led.save_recurring(msg["recurring"])
        led.run_recurring()
    elif t == "flatsplit/recurring/delete":
        led.delete_recurring(msg["recurring_id"])
    elif t == "flatsplit/statement/import":
        res = led.add_transactions(msg["account"], parse_statement(msg["content"], msg.get("filename", ""), msg.get("date_format") or "auto"))
        out = state()
        out["import_result"] = res
        return out
    elif t == "flatsplit/transaction/ignore":
        led.set_transaction_ignored(msg["transaction_id"], msg["ignored"])
    elif t == "flatsplit/transaction/unlink":
        led.unlink_transaction(msg["transaction_id"])
    elif t == "flatsplit/transaction/reconcile":
        led.reconcile(msg["payment_id"], msg["transaction_id"])
    elif t == "flatsplit/transaction/to_payment":
        led.payment_from_transaction(msg["transaction_id"], msg["other"], "dev-user")
    elif t == "flatsplit/transaction/clear":
        led.clear_transactions(msg["account"])
    else:
        raise LedgerError(f"Unknown command {t}")
    return state()


HTML = """<!doctype html><html><head><meta name=viewport content="width=device-width,initial-scale=1">
<style>body{margin:0;--primary-color:#03a9f4;--primary-background-color:#fafafa;--card-background-color:#fff;
--primary-text-color:#212121;--secondary-text-color:#727272;--divider-color:#e0e0e0;--secondary-background-color:#f2f2f2}</style>
<script type=module src="/panel.js"></script></head><body><flatsplit-panel></flatsplit-panel>
<script type=module>
await customElements.whenDefined("flatsplit-panel");
const el = document.querySelector("flatsplit-panel");
el.hass = {
  callWS: async (msg) => { const r = await fetch("/ws", {method:"POST", body: JSON.stringify(msg)}); const j = await r.json();
    if (!r.ok) throw new Error(j.message); return j; },
  fetchWithAuth: (path, init) => fetch(path, init),
};
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self._send(200, HTML, "text/html")
        if self.path.startswith("/panel.js"):
            with open(os.path.join(PKG, "frontend", "flatsplit-panel.js"), "rb") as f:
                return self._send(200, f.read(), "text/javascript")
        if self.path.startswith("/media/"):
            path = os.path.join(MEDIA, os.path.basename(self.path))
            if os.path.exists(path):
                with open(path, "rb") as f:
                    return self._send(200, f.read(), "image/jpeg")
        self._send(404, "{}")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/api/flatsplit/receipt":
            name = uuid.uuid4().hex[:8] + ".jpg"
            with open(os.path.join(MEDIA, name), "wb") as f:
                f.write(body)
            return self._send(200, json.dumps({"id": f"media-source://media_source/local/flatsplit_receipts/{name}", "type": "image/jpeg"}))
        try:
            result = handle(json.loads(body))
            self._send(200, json.dumps(result))
        except (LedgerError, StatementError) as err:
            self._send(400, json.dumps({"message": str(err)}))

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    print(f"Flat Split dev UI on http://localhost:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
