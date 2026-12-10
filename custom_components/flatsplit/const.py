"""Constants for Flat Split."""

DOMAIN = "flatsplit"
VERSION = "0.1.0"

STORAGE_KEY = f"{DOMAIN}.ledger"
STORAGE_VERSION = 1

SIGNAL_UPDATED = f"{DOMAIN}_updated"

CONF_CURRENCY = "currency"
CONF_DATE_FORMAT = "date_format"
CONF_AI_ENTITY = "ai_task_entity"

PANEL_URL_PATH = "flatsplit"
PANEL_TITLE = "Flat Split"
PANEL_ICON = "mdi:account-cash"
PANEL_COMPONENT = "flatsplit-panel"
STATIC_URL = "/flatsplit_static"

RECEIPT_FOLDER = "flatsplit_receipts"
MAX_RECEIPT_BYTES = 15 * 1024 * 1024
RECEIPT_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/heic": "heic",
    "application/pdf": "pdf",
}

EVENT_EXPENSE_ADDED = f"{DOMAIN}_expense_added"
EVENT_PAYMENT_ADDED = f"{DOMAIN}_payment_added"
EVENT_PAYMENT_CONFIRMED = f"{DOMAIN}_payment_confirmed"
