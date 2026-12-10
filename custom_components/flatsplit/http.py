"""HTTP endpoint for uploading receipt images/PDFs."""

from __future__ import annotations

from http import HTTPStatus

from aiohttp import web

from homeassistant.components.http import KEY_HASS, KEY_HASS_USER, HomeAssistantView
from homeassistant.exceptions import HomeAssistantError

from .const import MAX_RECEIPT_BYTES, RECEIPT_TYPES
from .hub import get_hub


class ReceiptUploadView(HomeAssistantView):
    """POST the raw file body with its Content-Type header."""

    url = "/api/flatsplit/receipt"
    name = "api:flatsplit:receipt"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass = request.app[KEY_HASS]
        user = request[KEY_HASS_USER]
        hub = get_hub(hass)
        if hub is None:
            return self.json_message("Flat Split isn't set up", HTTPStatus.NOT_FOUND)
        if not user.is_admin and hub.ledger.member_for_user(user.id) is None:
            return self.json_message("Your user isn't linked to a flatmate yet", HTTPStatus.FORBIDDEN)

        content_type = (request.content_type or "").lower()
        if content_type not in RECEIPT_TYPES:
            return self.json_message("Upload a JPEG, PNG, WebP, HEIC image or a PDF", HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        too_big = self.json_message("That file is too big (15 MB max)", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        if request.content_length and request.content_length > MAX_RECEIPT_BYTES:
            return too_big
        try:
            body = await request.read()  # HA's server also caps request size
        except web.HTTPRequestEntityTooLarge:
            return too_big
        if len(body) > MAX_RECEIPT_BYTES:
            return too_big
        if not body:
            return self.json_message("Empty upload", HTTPStatus.BAD_REQUEST)
        try:
            receipt = await hub.async_save_receipt(body, content_type)
        except HomeAssistantError as err:
            return self.json_message(str(err), HTTPStatus.INTERNAL_SERVER_ERROR)
        return self.json(receipt)
