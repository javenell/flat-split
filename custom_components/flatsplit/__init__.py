"""Flat Split: share household expenses between flatmates."""

from __future__ import annotations

import logging
from pathlib import Path

import voluptuous as vol

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType

from .const import (
    DOMAIN,
    EVENT_PAYMENT_ADDED,
    PANEL_COMPONENT,
    PANEL_ICON,
    PANEL_TITLE,
    PANEL_URL_PATH,
    STATIC_URL,
    VERSION,
)
from .http import ReceiptUploadView
from .hub import FlatSplit, get_hub
from .ledger import LedgerError, to_cents
from .websocket import async_register_websocket

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

ADD_EXPENSE_SCHEMA = vol.Schema(
    {
        vol.Required("title"): cv.string,
        vol.Required("amount"): vol.Coerce(float),
        vol.Required("payer"): cv.string,
        vol.Optional("members"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("date"): cv.date,
        vol.Optional("category"): cv.string,
        vol.Optional("notes"): cv.string,
    }
)
RECORD_PAYMENT_SCHEMA = vol.Schema(
    {
        vol.Required("from"): cv.string,
        vol.Required("to"): cv.string,
        vol.Required("amount"): vol.Coerce(float),
        vol.Optional("note"): cv.string,
        vol.Optional("confirmed", default=False): cv.boolean,
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """One-time setup: frontend files, HTTP view, websocket API, services."""
    hass.data.setdefault(DOMAIN, {})
    await hass.http.async_register_static_paths(
        [StaticPathConfig(STATIC_URL, str(Path(__file__).parent / "frontend"), cache_headers=False)]
    )
    hass.http.register_view(ReceiptUploadView())
    async_register_websocket(hass)
    _register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hub = FlatSplit(hass, entry)
    await hub.async_load()
    entry.runtime_data = hub
    hass.data[DOMAIN]["hub"] = hub

    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name=PANEL_COMPONENT,
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        module_url=f"{STATIC_URL}/flatsplit-panel.js?v={VERSION}",
        require_admin=False,
        config={},
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Recurring costs: catch up now, then check shortly after midnight daily.
    hub.run_recurring()
    entry.async_on_unload(async_track_time_change(hass, hub.run_recurring, hour=0, minute=5, second=0))
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hub: FlatSplit = entry.runtime_data
        await hub.async_flush()
        frontend.async_remove_panel(hass, PANEL_URL_PATH)
        hass.data[DOMAIN].pop("hub", None)
    return unloaded


def _register_services(hass: HomeAssistant) -> None:
    def _hub() -> FlatSplit:
        hub = get_hub(hass)
        if hub is None:
            raise HomeAssistantError("Flat Split isn't set up")
        return hub

    async def add_expense(call: ServiceCall) -> ServiceResponse:
        hub = _hub()
        led = hub.ledger
        try:
            payer = led.find_member(call.data["payer"])
            members = [led.find_member(m) for m in call.data.get("members") or []] or led.active_member_ids()
            expense = led.save_expense(
                {
                    "title": call.data["title"],
                    "total": to_cents(call.data["amount"]),
                    "payer": payer,
                    "date": call.data.get("date"),
                    "category": call.data.get("category"),
                    "notes": call.data.get("notes"),
                    "split": {"mode": "equal", "members": members},
                },
                created_by=call.context.user_id,
            )
        except LedgerError as err:
            raise ServiceValidationError(str(err)) from err
        hub.changed()
        hub.fire_expense_added(expense)
        return {"id": expense["id"], "shares": {hub.name(m): c / 100 for m, c in expense["shares"].items()}}

    async def record_payment(call: ServiceCall) -> ServiceResponse:
        hub = _hub()
        led = hub.ledger
        try:
            payment = led.add_payment(
                led.find_member(call.data["from"]),
                led.find_member(call.data["to"]),
                to_cents(call.data["amount"]),
                note=call.data.get("note", ""),
                created_by=call.context.user_id,
            )
            if call.data["confirmed"]:
                led.confirm_payment(payment["id"], call.context.user_id)
        except LedgerError as err:
            raise ServiceValidationError(str(err)) from err
        hub.changed()
        hass.bus.async_fire(
            EVENT_PAYMENT_ADDED,
            {"id": payment["id"], "from": hub.name(payment["from"]), "to": hub.name(payment["to"]),
             "amount": payment["amount"] / 100, "currency": hub.currency, "status": payment["status"]},
        )
        return {"id": payment["id"]}

    async def run_recurring(call: ServiceCall) -> ServiceResponse:
        created = _hub().run_recurring()
        return {"created": [e["title"] + " " + e["date"] for e in created]}

    async def balances(call: ServiceCall) -> ServiceResponse:
        hub = _hub()
        bal = hub.ledger.balances()
        return {
            "currency": hub.currency,
            "balances": {hub.name(m): row["settled"] / 100 for m, row in bal.items()},
            "suggested_payments": [
                {"from": hub.name(t["from"]), "to": hub.name(t["to"]), "amount": t["amount"] / 100}
                for t in hub.ledger.settlements()
            ],
        }

    hass.services.async_register(DOMAIN, "add_expense", add_expense, ADD_EXPENSE_SCHEMA, SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "record_payment", record_payment, RECORD_PAYMENT_SCHEMA, SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "run_recurring", run_recurring, vol.Schema({}), SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "get_balances", balances, vol.Schema({}), SupportsResponse.ONLY)
