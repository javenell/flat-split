# Flat Split for Home Assistant

A custom integration for sharing household costs between flatmates. It adds a **Flat Split** panel to the sidebar for everyone in the house.

- **Receipts**: snap or upload a receipt. If you have an AI Task integration (OpenAI, Google Gemini, Anthropic, Ollama…), Flat Split reads the line items for you. Then tap names to say who had what. Any gap between the items and the receipt total (tax, fees, rounding) is shared in proportion to what each person had.
- **Flat overview**: one tab shows everyone's balance, the payments needed to settle up, payments waiting to be confirmed, and recent expenses. It also has quick buttons: **Split 3 ways** (or however many people you have), scan a receipt, custom split, record a payment.
- **Shared flat account**: add your joint bank account as a "flatmate" of type *Shared flat bank account*. It can pay bills (rent from the joint account) and receive money from people, but never takes a share. So "you owe the flat account $400" just works.
- **Flexible splits**: one tap to split equally between everyone, or put a cost all on one person. You can also split by shares (2:1:1), exact amounts per person (must add up to the total), or line by line.
- **Recurring costs**: rent, power, internet. Weekly, fortnightly, monthly, quarterly or yearly. If you leave the amount blank (a power bill that changes), a draft appears for the payer to fill in each time.
- **What do I owe?**: each person sees their balance and who to pay. They press "Mark as paid", and the recipient presses "Received" to confirm.
- **Bank statements**: import CSV or OFX/QFX exports. Flat Split suggests matches between transfers and recorded payments, so you can reconcile with one tap. You can also turn a bank transaction into an expense, or record it directly as a payment between two flatmates. Your transactions are private to you.
- **Sensors and events**: `sensor.flat_split_<name>_balance` for each person, with `owes` and `owed_by` attributes, plus events for notifications.

## Requirements

- Home Assistant **2025.8** or newer.
- A media folder (the default `/media` on Home Assistant OS) for storing receipts.
- Optional: an [AI Task](https://www.home-assistant.io/integrations/ai_task/) integration with a model that can read images, for reading receipts automatically. Without one, you type in the line items yourself.

## Install

**HACS (custom repository):** push this folder to a GitHub repo. Then in HACS go to ⋮ → *Custom repositories*, add the repo URL as type *Integration*, install **Flat Split** and restart Home Assistant.

**Manual:** copy `custom_components/flatsplit` into your Home Assistant `config/custom_components/` folder, then restart.

Then:

1. Go to **Settings → Devices & services → Add integration → Flat Split**. Pick your currency and bank-statement date format.
2. Open **Flat Split** in the sidebar, go to **Flatmates**, and add everyone. If you have a joint bank account, press **Add flat bank account** too. Link each person to their Home Assistant login so they see "You owe…" and can confirm payments. Flatmates without a Home Assistant login still work; an admin manages their side.
3. Each flatmate needs a (non-admin is fine) Home Assistant user to use the panel themselves. That includes the companion app.

## How balances work

Every expense records who paid and how much each person's share is. A person's balance is **what they paid minus their shares**, plus payments they sent, minus payments they received.

- Payments count once **confirmed** by the recipient, or once **matched** to a bank statement. Until then they show as "awaiting confirmation" and aren't suggested again.
- "You need to pay" suggests the fewest transfers that would square everyone up. Debts are combined: if you owe Bo $20 and Bo owes Cam $20, you may be told to pay Cam.

## The shared flat account

If rent and bills come out of a joint account that everyone pays into:

1. On **Flatmates**, press **Add flat bank account**.
2. Once a flat account exists, every new expense and recurring cost defaults to **Paid by: 🏦 Flat account**, which suits paying for most things with a card linked to the joint account. If someone pays with their own card, tap their name under "Paid by".
   Recurring costs (rent, power…) work the same way. Each time they fall due, everyone owes the account their share.
3. When you transfer money into the joint account, press **Mark as paid** next to "You → Flat account". Payments into the flat account are **confirmed automatically**, so your balance updates straight away. You can still match them on the flat account's bank statement for a paper trail.

Every flatmate can import and see the flat account's statements, unlike personal statements, which stay private. The flat account's balance shows how much the flat is owed in total. It also gets a sensor, e.g. `sensor.flat_split_flat_account_balance`.

## Bank statements

On the **Bank** tab, choose a CSV or OFX/QFX file exported from online banking. Flat Split recognises common column names: Date, Amount, or Debit/Credit, and Description, Payee, Particulars, Reference and so on. It skips account-info lines at the top of the file. It works out DD/MM against MM/DD from the data, or you can set the format. Importing the same file twice doesn't create duplicates.

For each transaction you can:

- **Match**: shown when it looks like a payment someone recorded (same amount, right direction, within 7 days).
- **Split as expense**: for a debit, such as a bill you paid. This opens the expense form pre-filled.
- **Was a payment to/from them**: records and reconciles a transfer in one step.
- **Ignore**: for your personal spending. **Forget unmatched transactions** deletes everything you haven't used.

Only the account owner sees their transactions. Admins can also import for flatmates who have no Home Assistant login.

## Automations

Events:

| Event | Data |
| --- | --- |
| `flatsplit_expense_added` | `title`, `total`, `payer`, `shares` (name → amount), `recurring`, `status` |
| `flatsplit_payment_added` | `from`, `to`, `amount`, `status` |
| `flatsplit_payment_confirmed` | `from`, `to`, `amount` |

Example: tell the recipient that someone says they've paid.

```yaml
automation:
  - alias: Flat Split - payment to confirm
    triggers:
      - trigger: event
        event_type: flatsplit_payment_added
        event_data:
          status: pending
    actions:
      - action: notify.mobile_app_alex_phone   # map per person as you like
        data:
          title: "Flat Split"
          message: "{{ trigger.event.data.from }} says they paid {{ trigger.event.data.to }} ${{ trigger.event.data.amount }}"
```

Actions:

- `flatsplit.add_expense`: `title`, `amount`, `payer` (name), optional `members` (names; default everyone), `date`, `category`, `notes`. Splits equally.
- `flatsplit.record_payment`: `from`, `to`, `amount`, optional `note`, `confirmed`.
- `flatsplit.run_recurring`: creates any recurring costs that are due. This also runs daily at 00:05 and at startup.
- `flatsplit.get_balances`: returns everyone's balance and the suggested payments.

## Permissions

| | Admin | Linked flatmate | Other users |
| --- | --- | --- | --- |
| See balances and expenses | ✔ | ✔ | ✔ (read only) |
| Add, edit or delete expenses and recurring costs | ✔ | ✔ | |
| Record a payment | any | ones they're part of, or involving the flat account | |
| Confirm a payment | ✔ | money sent to them (payments into the flat account confirm automatically) | |
| Add, edit or remove flatmates | ✔ | | |
| Import and see bank statements | own + unlinked flatmates + flat account | own + flat account | |

## Data

- Ledger: `config/.storage/flatsplit.ledger` (JSON, included in Home Assistant backups).
- Receipts: `<media>/flatsplit_receipts/`. A receipt is deleted when its expense is deleted.

## Development

- `python -m pytest tests`: unit tests for the ledger, splitting, recurring dates, statement parsing and AI-response parsing. No Home Assistant needed.
- `python -m pytest tests_ha`: integration tests. Needs `pip install pytest-homeassistant-custom-component` on Python 3.13+.
- `python dev/dev_server.py`: runs the panel at http://localhost:8765 against the real ledger with sample data. AI reading returns canned items. Handy for UI work without Home Assistant.
