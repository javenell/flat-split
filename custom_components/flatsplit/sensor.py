"""A balance sensor per flatmate, for dashboards and automations."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_UPDATED
from .hub import FlatSplit


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    hub: FlatSplit = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_new_members() -> None:
        new = [MemberBalanceSensor(hub, mid) for mid in hub.ledger.members if mid not in known]
        if new:
            known.update(sensor.member_id for sensor in new)
            async_add_entities(new)

    add_new_members()
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_UPDATED, add_new_members))


class MemberBalanceSensor(SensorEntity):
    """Positive = the flat owes them; negative = they owe the flat."""

    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:account-cash"

    def __init__(self, hub: FlatSplit, member_id: str) -> None:
        self.hub = hub
        self.member_id = member_id
        self._attr_unique_id = f"{DOMAIN}_{member_id}_balance"
        self._attr_native_unit_of_measurement = hub.currency
        member = hub.ledger.members.get(member_id, {})
        self._attr_name = f"Flat Split {member.get('name', member_id)} balance"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATED, self.async_write_ha_state))

    @property
    def available(self) -> bool:
        member = self.hub.ledger.members.get(self.member_id)
        return bool(member and member.get("active", True))

    @property
    def native_value(self) -> float | None:
        row = self.hub.ledger.balances().get(self.member_id)
        return round(row["settled"] / 100, 2) if row else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        led = self.hub.ledger
        row = led.balances().get(self.member_id)
        if not row:
            return {}
        plan = led.settlements()
        name = self.hub.name
        unconfirmed_to_me = [
            p for p in led.data["payments"].values() if p["to"] == self.member_id and p["status"] == "pending"
        ]
        return {
            "member": name(self.member_id),
            "projected": round(row["projected"] / 100, 2),
            "pending_out": round(row["pending_out"] / 100, 2),
            "pending_in": round(row["pending_in"] / 100, 2),
            "owes": [{"to": name(t["to"]), "amount": t["amount"] / 100} for t in plan if t["from"] == self.member_id],
            "owed_by": [{"from": name(t["from"]), "amount": t["amount"] / 100} for t in plan if t["to"] == self.member_id],
            "payments_to_confirm": len(unconfirmed_to_me),
            "draft_expenses": sum(
                1 for e in led.data["expenses"].values() if e["status"] == "draft" and e["payer"] == self.member_id
            ),
        }
