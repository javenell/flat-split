"""Integration tests against a real (test) Home Assistant.

Needs: pip install pytest-homeassistant-custom-component
Run from the repo root: python -m pytest tests_ha -p no:cacheprovider
"""

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

DOMAIN = "flatsplit"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def setup(hass: HomeAssistant, tmp_path):
    hass.config.media_dirs = {"local": str(tmp_path)}
    hass.config.currency = "NZD"
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"currency": "NZD", "date_format": "auto"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_full_flow(hass: HomeAssistant, setup, hass_ws_client, hass_client, hass_admin_user, tmp_path):
    client = await hass_ws_client(hass)

    async def ws(**msg):
        await client.send_json_auto_id(msg)
        res = await client.receive_json()
        assert res["success"], res
        return res["result"]

    # Panel registered
    assert "flatsplit" in hass.data["frontend_panels"]

    await ws(type="flatsplit/member/save", name="Alex", user_id=hass_admin_user.id)
    state = await ws(type="flatsplit/member/save", name="Bo")
    me = state["me"]
    bo = next(m["id"] for m in state["members"] if m["name"] == "Bo")
    assert me and me != bo

    # Expense via websocket -> sensors appear and update
    events = []
    hass.bus.async_listen("flatsplit_expense_added", lambda e: events.append(e))
    state = await ws(type="flatsplit/expense/save", expense={
        "title": "Groceries", "payer": me, "total": 5000, "date": "2026-12-01",
        "split": {"mode": "equal", "members": [me, bo]}})
    await hass.async_block_till_done()
    assert state["balances"][bo]["settled"] == -2500
    assert len(events) == 1 and events[0].data["shares"] == {"Alex": 25.0, "Bo": 25.0}

    sensors = {s.attributes.get("member"): s for s in hass.states.async_all("sensor")}
    assert float(sensors["Alex"].state) == 25.0
    assert float(sensors["Bo"].state) == -25.0
    assert sensors["Bo"].attributes["owes"] == [{"to": "Alex", "amount": 25.0}]
    assert sensors["Bo"].attributes["unit_of_measurement"] == "NZD"

    # Service call with response
    res = await hass.services.async_call(DOMAIN, "add_expense",
                                         {"title": "Milk", "amount": 4, "payer": "Bo"},
                                         blocking=True, return_response=True)
    assert res["shares"] == {"Alex": 2.0, "Bo": 2.0}
    bal = await hass.services.async_call(DOMAIN, "get_balances", {}, blocking=True, return_response=True)
    assert bal["balances"] == {"Alex": 23.0, "Bo": -23.0}

    # Bank statement import + record transfer from Bo
    csv = "Date,Amount,Payee\n02/12/2026,23.00,BO\n02/12/2026,-9.00,CAFE\n"
    state = await ws(type="flatsplit/statement/import", account=me, content=csv, filename="s.csv")
    assert state["import_result"] == {"added": 2, "duplicates": 0}
    credit = next(t for t in state["transactions"] if t["amount"] == 2300)
    state = await ws(type="flatsplit/transaction/to_payment", transaction_id=credit["id"], other=bo)
    assert state["payments"][0]["status"] == "reconciled"
    assert state["balances"][bo]["settled"] == 0

    # Receipt upload over HTTP lands in the media folder
    http = await hass_client()
    resp = await http.post("/api/flatsplit/receipt", data=b"\xff\xd8fakejpeg", headers={"Content-Type": "image/jpeg"})
    assert resp.status == 200, await resp.text()
    receipt = await resp.json()
    assert receipt["id"].startswith("media-source://media_source/local/flatsplit_receipts/")
    assert len(list((tmp_path / "flatsplit_receipts").iterdir())) == 1

    # Recurring cost created immediately when due
    state = await ws(type="flatsplit/recurring/save", recurring={
        "title": "Rent", "payer": me, "amount": 100000, "frequency": "weekly", "start_date": "2026-01-01",
        "split": {"mode": "equal", "members": [me, bo]}})
    assert any(e["title"] == "Rent" for e in state["expenses"])

    # Data persists through a reload
    await hass.config_entries.async_reload(setup.entry_id)
    await hass.async_block_till_done()
    state = await ws(type="flatsplit/state")
    assert any(e["title"] == "Groceries" for e in state["expenses"])


async def test_non_member_is_read_only(hass: HomeAssistant, setup, hass_ws_client, hass_read_only_access_token):
    client = await hass_ws_client(hass, hass_read_only_access_token)
    await client.send_json_auto_id({"type": "flatsplit/member/save", "name": "Sneaky"})
    res = await client.receive_json()
    assert not res["success"] and res["error"]["code"] == "unauthorized"
    await client.send_json_auto_id({"type": "flatsplit/state"})
    res = await client.receive_json()
    assert res["success"] and res["result"]["me"] is None


async def test_flat_account_permissions(hass: HomeAssistant, setup, hass_ws_client, hass_admin_user, hass_read_only_user, hass_read_only_access_token):
    admin = await hass_ws_client(hass)

    async def call(client, **msg):
        await client.send_json_auto_id(msg)
        return await client.receive_json()

    await call(admin, type="flatsplit/member/save", name="Alex", user_id=hass_admin_user.id)
    await call(admin, type="flatsplit/member/save", name="Bo", user_id=hass_read_only_user.id)
    res = await call(admin, type="flatsplit/member/save", name="Flat account", kind="account")
    assert res["success"], res
    st = res["result"]
    ids = {m["name"]: m["id"] for m in st["members"]}
    acct = ids["Flat account"]

    # Account can't take a share
    res = await call(admin, type="flatsplit/expense/save", expense={
        "title": "x", "payer": ids["Alex"], "total": 300,
        "split": {"mode": "equal", "members": [ids["Alex"], acct]}})
    assert not res["success"] and "shared account" in res["error"]["message"]

    # Rent paid from the account
    res = await call(admin, type="flatsplit/expense/save", expense={
        "title": "Rent", "payer": acct, "total": 100000,
        "split": {"mode": "equal", "members": [ids["Alex"], ids["Bo"]]}})
    assert res["success"]

    bo = await hass_ws_client(hass, hass_read_only_access_token)
    st = (await call(bo, type="flatsplit/state"))["result"]
    assert acct in st["statement_accounts"]  # flatmates see the shared account
    assert ids["Alex"] not in st["statement_accounts"]  # but not each other's

    # Bo pays the account: confirmed automatically, no one has to approve it
    events = []
    hass.bus.async_listen("flatsplit_payment_added", lambda e: events.append(e))
    res = await call(bo, type="flatsplit/payment/add", **{"from": ids["Bo"], "to": acct, "amount": 50000})
    assert res["success"], res
    pay = next(p for p in res["result"]["payments"] if p["to"] == acct)
    assert pay["status"] == "confirmed"
    assert res["result"]["balances"][ids["Bo"]]["settled"] == 0
    await hass.async_block_till_done()
    assert events[0].data["status"] == "confirmed"
