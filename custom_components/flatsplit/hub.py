"""Runtime object that owns the ledger, storage and receipt files."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_AI_ENTITY,
    CONF_CURRENCY,
    CONF_DATE_FORMAT,
    DOMAIN,
    EVENT_EXPENSE_ADDED,
    RECEIPT_FOLDER,
    RECEIPT_TYPES,
    SIGNAL_UPDATED,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .ledger import Ledger
from .receipt_text import RECEIPT_PROMPT, parse_ai_receipt

_LOGGER = logging.getLogger(__name__)
MEDIA_PREFIX = "media-source://media_source/"


class FlatSplit:
    """Holds the ledger and persists it."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.ledger = Ledger()

    async def async_load(self) -> None:
        self.ledger = Ledger(await self.store.async_load())

    async def async_flush(self) -> None:
        await self.store.async_save(self.ledger.data)

    # -- options ---------------------------------------------------------

    @property
    def currency(self) -> str:
        return self.entry.options.get(CONF_CURRENCY) or self.hass.config.currency

    @property
    def date_format(self) -> str:
        return self.entry.options.get(CONF_DATE_FORMAT, "auto")

    @property
    def ai_entity(self) -> str | None:
        return self.entry.options.get(CONF_AI_ENTITY) or None

    @property
    def ai_available(self) -> bool:
        return self.hass.services.has_service("ai_task", "generate_data")

    # -- change handling ---------------------------------------------------

    @callback
    def changed(self) -> None:
        self.store.async_delay_save(lambda: self.ledger.data, 1)
        async_dispatcher_send(self.hass, SIGNAL_UPDATED)

    def name(self, member_id: str | None) -> str:
        member = self.ledger.members.get(member_id or "")
        return member["name"] if member else "?"

    @callback
    def fire_expense_added(self, expense: dict) -> None:
        self.hass.bus.async_fire(
            EVENT_EXPENSE_ADDED,
            {
                "id": expense["id"],
                "title": expense["title"],
                "total": expense["total"] / 100,
                "currency": self.currency,
                "payer": self.name(expense["payer"]),
                "status": expense["status"],
                "shares": {self.name(m): c / 100 for m, c in expense["shares"].items()},
                "recurring": bool(expense.get("recurring_id")),
            },
        )

    @callback
    def run_recurring(self, *_: Any) -> list[dict]:
        created = self.ledger.run_recurring(dt_util.now().date())
        if created:
            _LOGGER.debug("Created %d recurring expenses", len(created))
            for expense in created:
                self.fire_expense_added(expense)
            self.changed()
        return created

    # -- receipts ------------------------------------------------------------

    def _media_root(self) -> tuple[str, Path]:
        dirs = self.hass.config.media_dirs
        if not dirs:
            raise HomeAssistantError("Home Assistant has no media folder configured, so receipts can't be stored")
        key = "local" if "local" in dirs else next(iter(dirs))
        return key, Path(dirs[key])

    async def async_save_receipt(self, content: bytes, content_type: str) -> dict:
        ext = RECEIPT_TYPES.get(content_type)
        if not ext:
            raise HomeAssistantError(f"Unsupported receipt type {content_type}")
        key, root = self._media_root()
        name = f"{dt_util.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.{ext}"
        folder = root / RECEIPT_FOLDER

        def _write() -> None:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(content)

        await self.hass.async_add_executor_job(_write)
        return {"id": f"{MEDIA_PREFIX}{key}/{RECEIPT_FOLDER}/{name}", "type": content_type}

    async def async_delete_receipt(self, receipt: dict | None) -> None:
        """Delete a receipt file we stored (only ever inside our own folder)."""
        if not receipt or not str(receipt.get("id", "")).startswith(MEDIA_PREFIX):
            return
        key, _, rel = receipt["id"][len(MEDIA_PREFIX):].partition("/")
        root = self.hass.config.media_dirs.get(key)
        if not root or not rel.startswith(f"{RECEIPT_FOLDER}/"):
            return
        path = (Path(root) / rel).resolve()
        if path.parent != (Path(root) / RECEIPT_FOLDER).resolve():
            return
        if any(e.get("receipt", {}) and e["receipt"].get("id") == receipt["id"] for e in self.ledger.data["expenses"].values()):
            return  # still used by another expense
        await self.hass.async_add_executor_job(lambda: path.unlink(missing_ok=True))

    async def async_read_receipt(self, receipt: dict) -> dict:
        """Ask the configured AI Task entity to read the line items."""
        if not self.ai_available:
            raise HomeAssistantError(
                "No AI Task integration is set up. Add one (e.g. OpenAI, Google Gemini, Anthropic or Ollama) "
                "under Settings → Devices & services, then set it as the default AI Task entity."
            )
        data: dict[str, Any] = {
            "task_name": "Flat Split receipt",
            "instructions": RECEIPT_PROMPT,
            "attachments": [{"media_content_id": receipt["id"], "media_content_type": receipt["type"]}],
        }
        if self.ai_entity:
            data["entity_id"] = self.ai_entity
        response = await self.hass.services.async_call(
            "ai_task", "generate_data", data, blocking=True, return_response=True
        )
        return parse_ai_receipt((response or {}).get("data"))


def get_hub(hass: HomeAssistant) -> FlatSplit | None:
    return hass.data.get(DOMAIN, {}).get("hub")
