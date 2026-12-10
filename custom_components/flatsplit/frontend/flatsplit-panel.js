/* Flat Split sidebar panel. Plain web component, no build step. */

const TABS = [
  ["flat", "Flat"],
  ["me", "Me"],
  ["expenses", "Expenses"],
  ["recurring", "Recurring"],
  ["bank", "Bank"],
  ["payments", "Payments"],
  ["people", "Flatmates"],
];
const MODES = [
  ["equal", "Equally"],
  ["shares", "By shares"],
  ["exact", "Exact amounts"],
  ["items", "By line item"],
];
const FREQS = [
  ["weekly", "Weekly"],
  ["fortnightly", "Fortnightly"],
  ["monthly", "Monthly"],
  ["quarterly", "Quarterly"],
  ["yearly", "Yearly"],
];

const esc = (v) =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const today = () => new Date().toLocaleDateString("en-CA");
const toCents = (t) => {
  if (t === undefined || t === null) return 0;
  const s = String(t).replace(/[^0-9.\-]/g, "");
  const v = Math.round(parseFloat(s) * 100);
  return Number.isFinite(v) ? v : 0;
};
const centsText = (c) => (c ? (c / 100).toFixed(2) : "");
const niceDate = (d) => {
  if (!d) return "";
  const dt = new Date(d + "T00:00:00");
  return dt.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
};

class FlatSplitPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.s = null;
    this.tab = "flat";
    this.modal = null; // {kind, ...}
    this.bankFilter = "todo";
    this.search = "";
    this.urls = {};
    this.previewTimer = null;
  }

  // ---- HA plumbing -------------------------------------------------------

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) mb.hass = hass;
    if (first && this._built) this.load();
  }
  set narrow(n) {
    this._narrow = n;
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) mb.narrow = n;
  }
  set panel(_p) {}
  set route(_r) {}

  connectedCallback() {
    if (this._built) return;
    this._built = true;
    this.shadowRoot.innerHTML = `<style>${CSS}</style>
      <div class="toolbar"><ha-menu-button></ha-menu-button><div class="title">Flat Split</div></div>
      <div id="page"><div class="loading">Loading…</div></div>
      <div id="modal"></div><div id="toast"></div>`;
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (this._hass) mb.hass = this._hass;
    mb.narrow = this._narrow;
    this.shadowRoot.addEventListener("click", (e) => this.onClick(e));
    this.shadowRoot.addEventListener("input", (e) => this.onInput(e));
    this.shadowRoot.addEventListener("change", (e) => this.onChange(e));
    this._onVisible = () => document.visibilityState === "visible" && !this.modal && this.load();
    document.addEventListener("visibilitychange", this._onVisible);
    this._poll = setInterval(() => !this.modal && document.visibilityState === "visible" && this.load(), 60000);
    if (this._hass) this.load();
  }
  disconnectedCallback() {
    document.removeEventListener("visibilitychange", this._onVisible);
    clearInterval(this._poll);
    this._built = false;
  }

  ws(msg) {
    return this._hass.callWS(msg);
  }

  async load() {
    try {
      this.s = await this.ws({ type: "flatsplit/state" });
      if (this.s.is_admin && !this.users) {
        this.users = await this.ws({ type: "flatsplit/users" }).catch(() => []);
      }
      this.renderPage();
    } catch (err) {
      this.$("#page").innerHTML = `<div class="card error">Couldn't load Flat Split: ${esc(err.message)}</div>`;
    }
  }

  /** Run a mutating command; the backend replies with fresh state. */
  async act(msg, ok, { close = true } = {}) {
    try {
      const res = await this.ws(msg);
      if (res && res.members) this.s = res;
      if (close) this.modal = null;
      this.renderPage();
      this.renderModal();
      if (ok) this.toast(typeof ok === "function" ? ok(res) : ok);
      return res;
    } catch (err) {
      this.toast(err.message || String(err), true);
      return null;
    }
  }

  $(sel) {
    return this.shadowRoot.querySelector(sel);
  }

  toast(msg, error = false) {
    const el = this.$("#toast");
    el.innerHTML = `<div class="toast ${error ? "bad" : ""}">${esc(msg)}</div>`;
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => (el.innerHTML = ""), error ? 6000 : 3000);
  }

  // ---- helpers -------------------------------------------------------------

  money(c) {
    const cur = this.s?.currency || "USD";
    try {
      return new Intl.NumberFormat(undefined, { style: "currency", currency: cur }).format((c || 0) / 100);
    } catch (_e) {
      return `${((c || 0) / 100).toFixed(2)} ${cur}`;
    }
  }
  name(id) {
    return this.s.members.find((m) => m.id === id)?.name || "?";
  }
  active() {
    return this.s.members.filter((m) => m.active !== false);
  }
  isMe(id) {
    return id && id === this.s.me;
  }
  who(id) {
    return this.isMe(id) ? "You" : esc(this.name(id));
  }
  /** Active people (not shared accounts): the ones costs get split between. */
  people() {
    return this.s.members.filter((m) => m.active !== false && m.kind !== "account");
  }
  flatAccount() {
    return this.s.members.find((m) => m.kind === "account" && m.active !== false);
  }
  isAccount(id) {
    return this.s.members.find((m) => m.id === id)?.kind === "account";
  }
  /** Mirrors the backend rules for recording a payment. */
  canRecord(from, to) {
    return this.s.is_admin || (this.s.me && (from === this.s.me || to === this.s.me || this.isAccount(from) || this.isAccount(to)));
  }
  canConfirm(p) {
    if (p.status !== "pending") return false;
    if (this.s.is_admin) return true;
    if (!this.s.me) return false;
    return this.isAccount(p.to) ? p.from !== this.s.me : p.to === this.s.me;
  }
  canAct() {
    return this.s.is_admin || this.s.me;
  }

  // ---- page rendering ---------------------------------------------------------

  renderPage() {
    if (!this.s) return;
    const tabs = TABS.map(
      ([k, label]) => `<button class="tab ${this.tab === k ? "on" : ""}" data-action="tab" data-tab="${k}">${label}${this.badge(k)}</button>`
    ).join("");
    let body;
    if (!this.s.members.length) body = this.viewEmpty();
    else body = this["view_" + this.tab]();
    this.$("#page").innerHTML = `<div class="tabs">${tabs}</div><div class="content">${body}</div>`;
  }

  badge(tab) {
    const s = this.s;
    let n = 0;
    if (tab === "flat") {
      n = s.payments.filter((p) => this.canConfirm(p)).length;
    } else if (tab === "me") {
      n = s.payments.filter((p) => this.canConfirm(p)).length +
        s.expenses.filter((e) => e.status === "draft").length;
    } else if (tab === "bank") {
      n = s.transactions.filter((t) => t.status === "new").length;
    }
    return n ? `<span class="badge">${n}</span>` : "";
  }

  viewEmpty() {
    if (this.s.is_admin) {
      this.tab = "people";
      return `<div class="card"><h2>Welcome to Flat Split</h2><p>Start by adding everyone in the flat. Link each person to their Home Assistant user so they can see what they owe and confirm payments.</p>
      <button class="primary" data-action="member-new">Add flatmate</button></div>`;
    }
    return `<div class="card"><h2>Welcome to Flat Split</h2><p>Ask a Home Assistant admin to add the flatmates.</p></div>`;
  }

  view_flat() {
    const s = this.s;
    const bal = s.balances;
    const n = this.people().length;
    let html = "";
    if (this.canAct()) {
      html += `<div class="actions">
        <button class="primary" data-action="exp-quick">➗ Split ${n} ways</button>
        <label class="button">📷 Scan receipt<input type="file" accept="image/*,application/pdf" capture="environment" data-file="scan" hidden></label>
        <button data-action="exp-new">Custom split</button>
        <button data-action="pay-new">Record a payment</button></div>`;
    }

    // Everyone's balance
    const tiles = this.active()
      .map((m) => {
        const b = bal[m.id] || { settled: 0, paid: 0, share: 0, pending_in: 0, pending_out: 0 };
        const v = b.settled;
        const acct = m.kind === "account";
        const label = v > 0 ? (acct ? "owed to the account" : "is owed") : v < 0 ? "owes" : "all square";
        const pend = [];
        if (b.pending_out) pend.push(`${this.money(b.pending_out)} sent, unconfirmed`);
        if (b.pending_in) pend.push(`${this.money(b.pending_in)} incoming, unconfirmed`);
        return `<div class="tile ${acct ? "acct" : ""}">
          <div class="tile-name">${acct ? "🏦 " : ""}${esc(m.name)}${this.isMe(m.id) ? ' <span class="muted">(you)</span>' : ""}</div>
          <div class="tile-amt ${v > 0 ? "pos" : v < 0 ? "neg" : "muted"}">${v ? this.money(Math.abs(v)) : "—"}</div>
          <div class="small ${v > 0 ? "pos" : v < 0 ? "neg" : "muted"}">${label}</div>
          <div class="muted small">${acct ? `paid ${this.money(b.paid)} of bills` : `paid ${this.money(b.paid)} · share ${this.money(b.share)}`}</div>
          ${pend.map((t) => `<div class="muted small">${t}</div>`).join("")}</div>`;
      })
      .join("");
    html += `<div class="card"><h3>Balances</h3><div class="tiles">${tiles}</div></div>`;

    // How to settle up
    const plan = s.settlements;
    html += `<div class="card"><h3>To settle up</h3>${
      plan.length
        ? plan
            .map((t) => `<div class="row"><div class="grow">${this.who(t.from)} → ${this.who(t.to)}</div><b>${this.money(t.amount)}</b>
              ${this.canRecord(t.from, t.to) ? `<button class="small" data-action="pay-new" data-from="${t.from}" data-to="${t.to}" data-amount="${t.amount}">Mark as paid</button>` : ""}</div>`)
            .join("")
        : '<div class="muted pad">Everyone is square. 🎉</div>'
    }</div>`;

    const pending = s.payments.filter((p) => p.status === "pending");
    if (pending.length) {
      html += `<div class="card"><h3>Payments waiting for confirmation</h3>${pending
        .map((p) => `<div class="row"><div class="grow">${this.who(p.from)} → ${this.who(p.to)} <b>${this.money(p.amount)}</b>
          <div class="muted small">${niceDate(p.date)}${p.note ? " · " + esc(p.note) : ""}</div></div>
          ${this.canConfirm(p) ? `<button class="small primary" data-action="pay-confirm" data-id="${p.id}">Received</button>` : ""}</div>`)
        .join("")}</div>`;
    }

    const drafts = s.expenses.filter((e) => e.status === "draft");
    if (drafts.length) {
      html += `<div class="card"><h3>Bills waiting for an amount</h3>${drafts
        .map((e) => `<div class="row"><div class="grow">${esc(e.title)}<div class="muted small">${niceDate(e.date)} · paid by ${this.who(e.payer)}</div></div>
          ${this.canAct() ? `<button class="small primary" data-action="exp-edit" data-id="${e.id}">Enter amount</button>` : ""}</div>`)
        .join("")}</div>`;
    }

    const recent = s.expenses.filter((e) => e.status !== "draft").slice(0, 6);
    html += `<div class="card"><h3>Recent expenses</h3>${
      recent
        .map((e) => `<div class="row click" data-action="exp-edit" data-id="${e.id}"><div class="date">${niceDate(e.date)}</div>
          <div class="grow">${esc(e.title)}<div class="muted small">${this.who(e.payer)} paid · ${Object.entries(e.shares)
            .map(([m, c]) => `${esc(this.name(m))} ${this.money(c)}`)
            .join(", ")}</div></div><div class="amt">${this.money(e.total)}</div></div>`)
        .join("") || '<div class="muted pad">No expenses yet.</div>'
    }${s.expenses.length > 6 ? '<div class="pad"><a href="#" data-action="tab" data-tab="expenses">See all expenses</a></div>' : ""}</div>`;
    return html;
  }

  view_me() {
    const s = this.s;
    const me = s.me;
    const bal = s.balances;
    let html = "";
    if (!me) {
      html += `<div class="card warn">Your Home Assistant user isn't linked to a flatmate${
        s.is_admin ? ` yet. <a href="#" data-action="tab" data-tab="people">Link it on the Flatmates tab</a>.` : `. Ask an admin to link it.`
      }</div>`;
    } else {
      const b = bal[me] || { settled: 0, pending_out: 0, pending_in: 0 };
      const headline =
        b.settled > 0 ? `You're owed <b class="pos">${this.money(b.settled)}</b>`
        : b.settled < 0 ? `You owe <b class="neg">${this.money(-b.settled)}</b>`
        : `You're all square`;
      const notes = [];
      if (b.pending_out) notes.push(`${this.money(b.pending_out)} you've sent is waiting to be confirmed`);
      if (b.pending_in) notes.push(`${this.money(b.pending_in)} sent to you needs your confirmation`);
      html += `<div class="card hero"><div class="big">${headline}</div>${notes.map((n) => `<div class="muted">${n}</div>`).join("")}</div>`;
    }

    // Payments to confirm
    const toConfirm = s.payments.filter((p) => this.canConfirm(p));
    if (toConfirm.length) {
      html += `<div class="card"><h3>Confirm money received</h3>${toConfirm
        .map(
          (p) => `<div class="row"><div class="grow">${this.who(p.from)} says they paid ${p.to === me ? "you" : esc(this.name(p.to))} <b>${this.money(p.amount)}</b>
            <div class="muted">${niceDate(p.date)}${p.note ? " · " + esc(p.note) : ""}</div></div>
            <button class="primary" data-action="pay-confirm" data-id="${p.id}">Received</button>
            <button class="text" data-action="pay-delete" data-id="${p.id}" data-msg="Remove this payment? Do this if the money never arrived.">Not received</button></div>`
        )
        .join("")}</div>`;
    }

    // What I owe / am owed
    const plan = s.settlements;
    const mine = me ? plan.filter((t) => t.from === me) : plan;
    if (mine.length) {
      html += `<div class="card"><h3>${me ? "You need to pay" : "Suggested payments to settle up"}</h3>${mine
        .map(
          (t) => `<div class="row"><div class="grow">${me ? "" : esc(this.name(t.from)) + " → "}${esc(this.name(t.to))} <b>${this.money(t.amount)}</b></div>
            ${this.canRecord(t.from, t.to) ? `<button class="primary" data-action="pay-new" data-from="${t.from}" data-to="${t.to}" data-amount="${t.amount}">Mark as paid</button>` : ""}</div>`
        )
        .join("")}<div class="muted small">Pay them by bank transfer, then press "Mark as paid". They confirm when the money arrives, or you can match it against your bank statement on the Bank tab.</div></div>`;
    }
    const owedToMe = me ? plan.filter((t) => t.to === me) : [];
    if (owedToMe.length) {
      html += `<div class="card"><h3>Owed to you</h3>${owedToMe
        .map((t) => `<div class="row"><div class="grow">${esc(this.name(t.from))} <b>${this.money(t.amount)}</b></div>
          <button class="text" data-action="pay-new" data-from="${t.from}" data-to="${t.to}" data-amount="${t.amount}">They paid me</button></div>`)
        .join("")}</div>`;
    }

    const waiting = s.payments.filter((p) => p.status === "pending" && p.from === me);
    if (waiting.length) {
      html += `<div class="card"><h3>Waiting for confirmation</h3>${waiting
        .map((p) => `<div class="row"><div class="grow">You paid ${esc(this.name(p.to))} <b>${this.money(p.amount)}</b><div class="muted">${niceDate(p.date)}</div></div>
          <button class="text" data-action="pay-delete" data-id="${p.id}" data-msg="Delete this payment?">Undo</button></div>`)
        .join("")}</div>`;
    }

    const drafts = s.expenses.filter((e) => e.status === "draft");
    if (drafts.length) {
      html += `<div class="card"><h3>Bills waiting for an amount</h3>${drafts
        .map((e) => `<div class="row"><div class="grow">${esc(e.title)}<div class="muted">${niceDate(e.date)} · paid by ${this.who(e.payer)}</div></div>
          <button class="primary" data-action="exp-edit" data-id="${e.id}">Enter amount</button></div>`)
        .join("")}</div>`;
    }

    return html;
  }

  view_expenses() {
    const s = this.s;
    const q = this.search.trim().toLowerCase();
    const list = s.expenses.filter(
      (e) => !q || e.title.toLowerCase().includes(q) || (e.category || "").toLowerCase().includes(q) || this.name(e.payer).toLowerCase().includes(q)
    );
    const actions = this.canAct()
      ? `<div class="actions"><button class="primary" data-action="exp-new">Add expense</button>
         <label class="button">📷 Scan receipt<input type="file" accept="image/*,application/pdf" capture="environment" data-file="scan" hidden></label></div>`
      : "";
    const rows = list
      .map((e) => {
        const myShare = s.me ? e.shares[s.me] || 0 : null;
        return `<div class="row click" data-action="exp-edit" data-id="${e.id}">
          <div class="date">${niceDate(e.date)}</div>
          <div class="grow">${esc(e.title)} ${e.status === "draft" ? '<span class="tag warn">needs amount</span>' : ""}${e.receipt ? ' <span title="Has receipt">🧾</span>' : ""}${e.recurring_id ? ' <span title="Recurring">🔁</span>' : ""}
            <div class="muted">${this.who(e.payer)} paid${e.category ? " · " + esc(e.category) : ""}</div></div>
          <div class="amt"><div>${e.status === "draft" ? "—" : this.money(e.total)}</div>${myShare ? `<div class="muted small">your share ${this.money(myShare)}</div>` : ""}</div></div>`;
      })
      .join("");
    return `${actions}<div class="card"><input class="search" placeholder="Search expenses" value="${esc(this.search)}" data-search>
      ${rows || '<div class="muted pad">No expenses yet.</div>'}</div>`;
  }

  view_recurring() {
    const s = this.s;
    const rows = s.recurring
      .map((r) => `<div class="row click" data-action="rec-edit" data-id="${r.id}">
        <div class="grow">${esc(r.title)} ${r.active ? "" : '<span class="tag">paused</span>'}
          <div class="muted">${FREQS.find((f) => f[0] === r.frequency)?.[1]} · paid by ${this.who(r.payer)} · ${this.splitSummary(r.split)}</div></div>
        <div class="amt"><div>${r.amount ? this.money(r.amount) : "varies"}</div><div class="muted small">${r.next_date && r.active ? "next " + niceDate(r.next_date) : "ended"}</div></div></div>`)
      .join("");
    return `${this.canAct() ? '<div class="actions"><button class="primary" data-action="rec-new">Add recurring cost</button></div>' : ""}
      <div class="card">${rows || '<div class="muted pad">No recurring costs. Add rent, power, internet and so on.</div>'}</div>
      <div class="muted small pad">Due costs are added automatically each day at 00:05. If you leave the amount blank (e.g. a power bill that changes), a draft is created for the payer to fill in.</div>`;
  }

  splitSummary(split) {
    if (split.mode === "equal") {
      const all = this.people().every((m) => split.members.includes(m.id)) && split.members.length === this.people().length;
      return all ? "split equally" : "split between " + split.members.map((m) => esc(this.name(m))).join(", ");
    }
    if (split.mode === "shares") return "split by shares";
    if (split.mode === "exact") return "fixed amounts";
    return "by item";
  }

  view_bank() {
    const s = this.s;
    if (!s.statement_accounts.length) {
      return `<div class="card warn">Link your Home Assistant user to a flatmate to import your bank statements.</div>`;
    }
    const accounts = [...s.statement_accounts].sort((a, b) => (this.isMe(b) ? 1 : 0) - (this.isMe(a) ? 1 : 0));
    const accOpts = accounts.map((a) => `<option value="${a}">${esc(this.name(a))}${this.isMe(a) ? " (you)" : ""}</option>`).join("");
    const importCard = `<div class="card"><h3>Import a bank statement</h3>
      <p class="muted small">Export a CSV or OFX/QFX file from your online banking. Only you can see your transactions. Others only see what you turn into an expense or payment.</p>
      <div class="form-row">
        ${s.statement_accounts.length > 1 ? `<label>Whose statement<select id="st-account">${accOpts}</select></label>` : `<input type="hidden" id="st-account" value="${s.statement_accounts[0]}">`}
        <label>Date format<select id="st-fmt"><option value="">Default (${esc(s.date_format)})</option><option value="auto">Detect</option><option value="DMY">Day/Month/Year</option><option value="MDY">Month/Day/Year</option></select></label>
        <label class="button primary">Choose file…<input type="file" accept=".csv,.ofx,.qfx,.txt,text/csv" data-file="statement" hidden></label>
      </div></div>`;

    const filters = [["todo", "Needs action"], ["done", "Matched"], ["ignored", "Ignored"], ["all", "All"]]
      .map(([k, l]) => `<button class="chip ${this.bankFilter === k ? "on" : ""}" data-action="bank-filter" data-f="${k}">${l}</button>`)
      .join("");
    const want = { todo: ["new"], done: ["expense", "payment"], ignored: ["ignored"], all: ["new", "expense", "payment", "ignored"] }[this.bankFilter];
    const txs = s.transactions.filter((t) => want.includes(t.status));
    const others = (acc) => this.active().filter((m) => m.id !== acc);

    const rows = txs
      .slice(0, 300)
      .map((t) => {
        let actions = "";
        let info = "";
        if (t.status === "new") {
          const sugg = (s.suggestions[t.id] || []).map((pid) => s.payments.find((p) => p.id === pid)).filter(Boolean);
          info = sugg
            .map((p) => `<div class="suggest">Looks like ${esc(this.name(p.from))} → ${esc(this.name(p.to))} ${this.money(p.amount)} (${niceDate(p.date)})
              <button class="primary small" data-action="tx-reconcile" data-id="${t.id}" data-pid="${p.id}">Match</button></div>`)
            .join("");
          const opts = others(t.account).map((m) => `<option value="${m.id}">${esc(m.name)}</option>`).join("");
          actions = `${t.amount < 0 ? `<button class="small" data-action="tx-expense" data-id="${t.id}">Split as expense</button>` : ""}
            <span class="inline"><select data-txother="${t.id}">${opts}</select><button class="small" data-action="tx-payment" data-id="${t.id}">${t.amount < 0 ? "Was a payment to them" : "Was a payment from them"}</button></span>
            <button class="small text" data-action="tx-ignore" data-id="${t.id}">Ignore</button>`;
        } else if (t.status === "ignored") {
          actions = `<button class="small text" data-action="tx-restore" data-id="${t.id}">Restore</button>`;
        } else {
          const exp = t.status === "expense" ? s.expenses.find((e) => e.id === t.link) : null;
          const pay = t.status === "payment" ? s.payments.find((p) => p.id === t.link) : null;
          info = `<div class="muted small">✔ ${exp ? "Expense: " + esc(exp.title) : pay ? `Payment ${esc(this.name(pay.from))} → ${esc(this.name(pay.to))}` : "Matched"}</div>`;
          actions = `<button class="small text" data-action="tx-unlink" data-id="${t.id}">Unmatch</button>`;
        }
        return `<div class="tx"><div class="row"><div class="date">${niceDate(t.date)}</div><div class="grow">${esc(t.description)}${
          s.statement_accounts.length > 1 ? `<div class="muted small">${esc(this.name(t.account))}'s account</div>` : ""
        }</div><div class="amt ${t.amount < 0 ? "neg" : "pos"}">${this.money(t.amount)}</div></div>${info}<div class="tx-actions">${actions}</div></div>`;
      })
      .join("");

    const clear = accounts
      .map((a) => `<button class="text small" data-action="tx-clear" data-acc="${a}">Forget ${this.isMe(a) ? "my" : esc(this.name(a)) + "'s"} unmatched transactions</button>`)
      .join(" ");
    return `${importCard}<div class="card"><div class="chips">${filters}</div>${rows || '<div class="muted pad">Nothing here.</div>'}
      ${txs.length > 300 ? '<div class="muted small pad">Showing the latest 300.</div>' : ""}</div><div class="pad">${clear}</div>`;
  }

  view_payments() {
    const s = this.s;
    const label = { pending: "awaiting confirmation", confirmed: "confirmed", reconciled: "matched to bank" };
    const rows = s.payments
      .map((p) => {
        const canConfirm = this.canConfirm(p);
        const canDelete = s.is_admin || (s.me && (p.from === s.me || p.to === s.me || this.isAccount(p.from) || this.isAccount(p.to)));
        return `<div class="row"><div class="date">${niceDate(p.date)}</div>
          <div class="grow">${this.who(p.from)} → ${this.who(p.to)}<div class="muted small"><span class="tag ${p.status}">${label[p.status]}</span>${p.note ? " " + esc(p.note) : ""}</div></div>
          <div class="amt">${this.money(p.amount)}</div>
          ${canConfirm ? `<button class="small primary" data-action="pay-confirm" data-id="${p.id}">Received</button>` : ""}
          ${canDelete ? `<button class="small text" data-action="pay-delete" data-id="${p.id}" data-msg="Delete this payment?">Delete</button>` : ""}</div>`;
      })
      .join("");
    return `${this.canAct() ? '<div class="actions"><button class="primary" data-action="pay-new">Record a payment</button></div>' : ""}
      <div class="card">${rows || '<div class="muted pad">No payments yet.</div>'}</div>`;
  }

  view_people() {
    const s = this.s;
    const rows = s.members
      .map((m) => {
        const user = (this.users || []).find((u) => u.id === m.user_id);
        return `<div class="row ${s.is_admin ? "click" : ""}" ${s.is_admin ? `data-action="member-edit" data-id="${m.id}"` : ""}>
          <div class="grow">${esc(m.name)} ${m.active === false ? '<span class="tag">inactive</span>' : ""}${this.isMe(m.id) ? ' <span class="muted">(you)</span>' : ""}
          ${m.kind === "account" ? '<span class="tag">shared bank account</span><div class="muted small">Pays bills and receives money; never takes a share</div>' : `<div class="muted small">${m.user_id ? "Linked to " + esc(user?.name || "a Home Assistant user") : "Not linked to a Home Assistant user"}</div>`}</div></div>`;
      })
      .join("");
    return `${s.is_admin ? '<div class="actions"><button class="primary" data-action="member-new">Add flatmate</button>' +
        (s.members.some((m) => m.kind === "account") ? "" : '<button data-action="member-new" data-account="1">Add flat bank account</button>') + "</div>" : ""}
      <div class="card">${rows || '<div class="muted pad">Nobody yet.</div>'}</div>
      <div class="muted small pad">Currency, statement date format and the AI used for reading receipts are under Settings → Devices &amp; services → Flat Split → Configure.
      Each flatmate also gets a balance sensor (e.g. <code>sensor.flat_split_alex_balance</code>) you can use on dashboards and in notifications.</div>`;
  }

  // ---- modals -----------------------------------------------------------------

  renderModal() {
    const host = this.$("#modal");
    if (!this.modal) {
      host.innerHTML = "";
      return;
    }
    const old = host.querySelector(".dialog");
    const scroll = old ? old.scrollTop : 0;
    const m = this.modal;
    const body = { expense: () => this.modalEditor(), recurring: () => this.modalEditor(), payment: () => this.modalPayment(), member: () => this.modalMember(), receipt: () => this.modalReceipt() }[m.kind]();
    host.innerHTML = `<div class="overlay" data-action="close-overlay"><div class="dialog">${body}</div></div>`;
    host.querySelector(".dialog").scrollTop = scroll;
    if (m.kind === "expense" || m.kind === "recurring") this.schedulePreview(0);
    if (m.receipt) this.showReceipt(m.receipt);
  }

  async showReceipt(receipt) {
    const el = this.$("#receipt-view");
    if (!el) return;
    try {
      if (!this.urls[receipt.id]) {
        const r = await this.ws({ type: "media_source/resolve_media", media_content_id: receipt.id });
        this.urls[receipt.id] = r.url;
      }
      const url = this.urls[receipt.id];
      const el2 = this.$("#receipt-view");
      if (!el2) return;
      el2.innerHTML = receipt.type === "application/pdf"
        ? `<a href="${esc(url)}" target="_blank" rel="noopener">Open receipt PDF</a>`
        : `<a href="${esc(url)}" target="_blank" rel="noopener"><img src="${esc(url)}" alt="Receipt"></a>`;
    } catch (err) {
      el.innerHTML = `<span class="muted">Couldn't load the receipt (${esc(err.message)})</span>`;
    }
  }

  splitPeople(ed) {
    const ids = new Set(this.people().map((m) => m.id));
    ed.members.forEach((m) => ids.add(m));
    Object.keys(ed.weights).forEach((m) => +ed.weights[m] && ids.add(m));
    Object.keys(ed.amounts).forEach((m) => toCents(ed.amounts[m]) && ids.add(m));
    ed.items.forEach((i) => i.members.forEach((m) => ids.add(m)));
    return this.s.members.filter((m) => ids.has(m.id));
  }

  newEditor(kind, prefill = {}) {
    const act = this.people().map((m) => m.id);
    return {
      kind,
      id: null,
      title: "",
      date: today(),
      // Most things go on the flat card, so default to the flat account when there is one.
      payer: this.flatAccount()?.id || (this.s.me && act.includes(this.s.me) ? this.s.me : act[0]),
      totalText: "",
      mode: "equal",
      members: [...act],
      weights: Object.fromEntries(act.map((m) => [m, "1"])),
      amounts: {},
      items: [],
      receipt: null,
      category: "",
      notes: "",
      transaction_id: null,
      status: "active",
      frequency: "monthly",
      start_date: today(),
      end_date: "",
      active: true,
      ...prefill,
    };
  }

  editorFrom(kind, src) {
    const ed = this.newEditor(kind, {
      id: src.id,
      title: src.title,
      payer: src.payer,
      category: src.category || "",
      notes: src.notes || "",
    });
    const split = src.split || { mode: "equal", members: [] };
    ed.mode = split.mode;
    if (split.mode === "equal") ed.members = [...split.members];
    if (split.mode === "shares") ed.weights = Object.fromEntries(Object.entries(split.weights).map(([k, v]) => [k, String(v)]));
    if (split.mode === "exact") ed.amounts = Object.fromEntries(Object.entries(split.amounts).map(([k, v]) => [k, centsText(v)]));
    if (kind === "expense") {
      Object.assign(ed, {
        date: src.date,
        totalText: centsText(src.total),
        items: (src.items || []).map((i) => ({ name: i.name, amountText: centsText(i.amount), members: [...i.members] })),
        receipt: src.receipt || null,
        transaction_id: src.transaction_id || null,
        status: src.status,
        recurring_id: src.recurring_id || null,
      });
    } else {
      Object.assign(ed, {
        totalText: centsText(src.amount),
        frequency: src.frequency,
        start_date: src.start_date,
        end_date: src.end_date || "",
        active: src.active !== false,
      });
    }
    return ed;
  }

  payload(ed) {
    const total = toCents(ed.totalText);
    let split;
    if (ed.mode === "equal") split = { mode: "equal", members: ed.members };
    else if (ed.mode === "shares") split = { mode: "shares", weights: Object.fromEntries(Object.entries(ed.weights).map(([k, v]) => [k, parseFloat(v) || 0])) };
    else if (ed.mode === "exact") split = { mode: "exact", amounts: Object.fromEntries(Object.entries(ed.amounts).map(([k, v]) => [k, toCents(v)])) };
    else split = { mode: "items" };
    if (ed.kind === "recurring") {
      return {
        id: ed.id, title: ed.title, amount: total, payer: ed.payer, split, frequency: ed.frequency,
        start_date: ed.start_date, end_date: ed.end_date || null, active: ed.active, category: ed.category,
      };
    }
    return {
      id: ed.id, title: ed.title, date: ed.date, payer: ed.payer, total, split,
      items: ed.items.map((i) => ({ name: i.name, amount: toCents(i.amountText), members: i.members })),
      receipt: ed.receipt, category: ed.category, notes: ed.notes, transaction_id: ed.transaction_id,
      status: ed.status === "draft" && !total ? "draft" : "active", recurring_id: ed.recurring_id,
    };
  }

  modalEditor() {
    const ed = this.modal;
    const isRec = ed.kind === "recurring";
    const people = this.splitPeople(ed);
    // Payer buttons: shared account first, then people.
    const payerChips = this.s.members
      .filter((m) => m.active !== false || m.id === ed.payer)
      .sort((a, b) => (b.kind === "account") - (a.kind === "account"))
      .map((m) => `<button class="chip ${m.id === ed.payer ? "on" : ""}" data-action="ed-payer" data-mid="${m.id}">${
        m.kind === "account" ? "🏦 " : ""}${esc(m.name)}${this.isMe(m.id) ? " (me)" : ""}</button>`)
      .join("");
    const modes = MODES.filter(([k]) => !(isRec && k === "items"))
      .map(([k, l]) => `<button class="chip ${ed.mode === k ? "on" : ""}" data-action="ed-mode" data-mode="${k}">${l}</button>`)
      .join("");

    let splitBody = "";
    if (ed.mode === "equal") {
      splitBody = `<div class="chips">${people
        .map((m) => `<button class="chip ${ed.members.includes(m.id) ? "on" : ""}" data-action="ed-toggle" data-mid="${m.id}">${esc(m.name)}</button>`)
        .join("")}</div>`;
    } else if (ed.mode === "shares") {
      splitBody = people
        .map((m) => `<label class="inline-field">${esc(m.name)}<input type="number" min="0" step="0.5" inputmode="decimal" value="${esc(ed.weights[m.id] ?? "0")}" data-bind="weights.${m.id}"></label>`)
        .join("") + `<div class="muted small">e.g. 2 / 1 / 1 means the first person pays half.</div>`;
    } else if (ed.mode === "exact") {
      splitBody = people
        .map((m) => `<label class="inline-field">${esc(m.name)}<input inputmode="decimal" placeholder="0.00" value="${esc(ed.amounts[m.id] ?? "")}" data-bind="amounts.${m.id}"></label>`)
        .join("");
    } else {
      const act = this.people();
      splitBody = `<div class="items">${ed.items
        .map((it, i) => `<div class="item">
          <div class="item-top"><input class="grow" placeholder="Item" value="${esc(it.name)}" data-bind="items.${i}.name">
          <input class="money" inputmode="decimal" placeholder="0.00" value="${esc(it.amountText)}" data-bind="items.${i}.amountText">
          <button class="icon" data-action="item-del" data-i="${i}" title="Remove">✕</button></div>
          <div class="chips">${act
            .map((m) => `<button class="chip small ${it.members.includes(m.id) ? "on" : ""}" data-action="item-toggle" data-i="${i}" data-mid="${m.id}">${esc(m.name)}</button>`)
            .join("")}<button class="chip small" data-action="item-all" data-i="${i}">All ${act.length}</button></div></div>`)
        .join("")}</div>
        <div class="actions"><button data-action="item-add">Add line item</button>
        ${ed.items.length ? `<span class="muted small">Assign every item to:</span>${act.map((m) => `<button class="chip small" data-action="items-only" data-mid="${m.id}">${esc(m.name)}</button>`).join("")}<button class="chip small" data-action="items-only" data-mid="*">Everyone</button>` : ""}</div>`;
    }

    const receipt = isRec ? "" : `<div class="receipt">
      ${ed.receipt ? `<div id="receipt-view" class="receipt-view muted">Loading receipt…</div>
        <div class="actions">${this.s.ai_available ? `<button data-action="ai-read" ${ed.aiBusy ? "disabled" : ""}>${ed.aiBusy ? "Reading receipt…" : "✨ Read items with AI"}</button>` : ""}
        <button class="text" data-action="receipt-remove">Remove receipt</button></div>`
        : `<label class="button">🧾 Attach receipt<input type="file" accept="image/*,application/pdf" data-file="attach" hidden></label>`}
      ${ed.uploading ? '<div class="muted">Uploading…</div>' : ""}
      ${ed.aiNote ? `<div class="muted small">${esc(ed.aiNote)}</div>` : ""}</div>`;

    const recurringFields = isRec ? `
      <div class="form-row"><label>How often<select data-bind="frequency">${FREQS.map(([k, l]) => `<option value="${k}" ${ed.frequency === k ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      <label>First due<input type="date" value="${esc(ed.start_date)}" data-bind="start_date"></label>
      <label>Ends (optional)<input type="date" value="${esc(ed.end_date)}" data-bind="end_date"></label></div>
      <label class="check"><input type="checkbox" ${ed.active ? "checked" : ""} data-bind="active"> Active</label>` : "";

    return `<h2>${ed.id ? "Edit" : "New"} ${isRec ? "recurring cost" : "expense"}</h2>
      ${ed.transaction_id ? '<div class="muted small">Linked to a bank transaction.</div>' : ""}
      ${ed.status === "draft" ? '<div class="card warn">This bill needs an amount before it counts.</div>' : ""}
      ${receipt}
      <div class="form-row"><label class="grow">What for<input value="${esc(ed.title)}" placeholder="${isRec ? "Rent, power, internet…" : "Groceries"}" data-bind="title"></label></div>
      <div class="form-row">
        <label>${isRec ? "Amount (blank if it varies)" : "Total"}<input class="money" inputmode="decimal" placeholder="0.00" value="${esc(ed.totalText)}" data-bind="totalText"></label>
        ${isRec ? "" : `<label>Date<input type="date" value="${esc(ed.date)}" data-bind="date"></label>`}
      </div>
      <div class="payer"><span class="muted small">Paid by</span><div class="chips">${payerChips}</div></div>
      ${recurringFields}
      <h3>Split</h3>${this.presets(ed)}<div class="chips">${modes}</div>
      <div class="split">${splitBody}</div>
      <div id="preview" class="preview"></div>
      <details ${ed.category || ed.notes ? "open" : ""}><summary>Category &amp; notes</summary>
        <div class="form-row"><label>Category<input value="${esc(ed.category)}" data-bind="category"></label>
        ${isRec ? "" : `<label class="grow">Notes<input value="${esc(ed.notes)}" data-bind="notes"></label>`}</div></details>
      <div class="dialog-actions">
        ${ed.id ? `<button class="text danger" data-action="${isRec ? "rec-delete" : "exp-delete"}">Delete</button>` : ""}
        <span class="grow"></span>
        <button class="text" data-action="close">Cancel</button>
        <button class="primary" data-action="${isRec ? "rec-save" : "exp-save"}">Save</button></div>`;
  }

  presets(ed) {
    const people = this.people();
    const allOn = ed.mode === "equal" && people.every((m) => ed.members.includes(m.id)) && ed.members.length === people.length;
    const only = ed.mode === "equal" && ed.members.length === 1 ? ed.members[0] : null;
    return `<div class="presets"><button class="${allOn ? "primary" : ""}" data-action="ed-preset" data-p="*">➗ Split ${people.length} ways</button>
      ${people.map((m) => `<button class="chip small ${only === m.id ? "on" : ""}" data-action="ed-preset" data-p="${m.id}">All on ${esc(m.name)}</button>`).join("")}</div>`;
  }

  schedulePreview(delay = 300) {
    clearTimeout(this.previewTimer);
    this.previewTimer = setTimeout(() => this.updatePreview(), delay);
  }

  async updatePreview() {
    const ed = this.modal;
    const el = this.$("#preview");
    if (!ed || !el) return;
    const p = this.payload(ed);
    const total = ed.kind === "recurring" ? p.amount : p.total;
    if (!total) {
      el.innerHTML = `<span class="muted">${ed.kind === "recurring" ? "No amount: each bill will be created as a draft for the payer to fill in." : "Enter the total to see who owes what."}</span>`;
      return;
    }
    let extra = "";
    if (ed.mode === "items") {
      const sum = p.items.reduce((a, i) => a + i.amount, 0);
      if (sum !== total && sum) {
        extra = `<div class="muted small">Items add up to ${this.money(sum)}. The ${this.money(Math.abs(total - sum))} ${total > sum ? "extra (tax, fees…)" : "difference"} is shared in proportion to each person's items.</div>`;
      }
    }
    if (ed.mode === "exact") {
      const sum = Object.values(p.split.amounts).reduce((a, v) => a + v, 0);
      const left = total - sum;
      extra = left ? `<div class="${left > 0 ? "warn-text" : "neg"} small">${left > 0 ? this.money(left) + " left to assign" : this.money(-left) + " too much assigned"}</div>` : "";
    }
    try {
      const r = await this.ws({ type: "flatsplit/expense/preview", expense: { total, split: p.split, items: p.items || [] } });
      if (this.modal !== ed) return;
      const out = this.$("#preview");
      if (!out) return;
      out.innerHTML = r.ok
        ? `<div class="shares">${Object.entries(r.shares)
            .map(([m, c]) => `<div><span>${esc(this.name(m))}</span><b>${this.money(c)}</b></div>`)
            .join("")}</div>${extra}`
        : `${extra || `<div class="neg small">${esc(r.error)}</div>`}`;
    } catch (_e) {
      /* ignore */
    }
  }

  modalPayment() {
    const p = this.modal;
    const s = this.s;
    const opts = (sel) => this.s.members
      .filter((m) => m.active !== false)
      .map((m) => `<option value="${m.id}" ${m.id === sel ? "selected" : ""}>${esc(m.name)}${this.isMe(m.id) ? " (you)" : ""}</option>`)
      .join("");
    return `<h2>Record a payment</h2>
      <div class="form-row"><label>From<select data-bind="from">${opts(p.from)}</select></label>
      <label>To<select data-bind="to">${opts(p.to)}</select></label></div>
      <div class="form-row"><label>Amount<input class="money" inputmode="decimal" value="${esc(p.amountText)}" data-bind="amountText"></label>
      <label>Date<input type="date" value="${esc(p.date)}" data-bind="date"></label></div>
      <div class="form-row"><label class="grow">Note<input value="${esc(p.note)}" placeholder="Bank transfer" data-bind="note"></label></div>
      <div class="muted small">${s.me && p.to === s.me ? "You're recording money you received, so it's confirmed straight away."
        : this.isAccount(p.to) ? "Payments into the flat account are confirmed automatically."
        : "The person who received it will be asked to confirm."}</div>
      <div class="dialog-actions"><span class="grow"></span><button class="text" data-action="close">Cancel</button>
      <button class="primary" data-action="pay-save">Save payment</button></div>`;
  }

  modalMember() {
    const m = this.modal;
    const taken = new Set(this.s.members.filter((x) => x.id !== m.id && x.user_id).map((x) => x.user_id));
    const users = (this.users || [])
      .filter((u) => !taken.has(u.id))
      .map((u) => `<option value="${u.id}" ${u.id === m.user_id ? "selected" : ""}>${esc(u.name)}</option>`)
      .join("");
    return `<h2>${m.id ? "Edit" : "Add"} flatmate</h2>
      <div class="form-row"><label class="grow">Name<input value="${esc(m.name)}" data-bind="name"></label></div>
      <div class="form-row"><label class="grow">Type<select data-bind="mkind">
        <option value="person" ${m.mkind !== "account" ? "selected" : ""}>Person</option>
        <option value="account" ${m.mkind === "account" ? "selected" : ""}>Shared flat bank account</option></select></label></div>
      ${m.mkind === "account"
        ? `<div class="muted small">A shared account can pay bills (e.g. rent paid from the joint account) and receive money from flatmates, but never takes a share of a cost. Every flatmate can see and import its bank statements.</div>`
        : `<div class="form-row"><label class="grow">Home Assistant user<select data-bind="user_id"><option value="">Not linked</option>${users}</select></label></div>
      <div class="muted small">Linking lets them see what they owe, confirm payments and import their own bank statements.</div>`}
      ${m.id ? `<label class="check"><input type="checkbox" ${m.active ? "checked" : ""} data-bind="active"> Active (untick when someone moves out)</label>` : ""}
      <div class="dialog-actions">${m.id ? '<button class="text danger" data-action="member-delete">Remove</button>' : ""}<span class="grow"></span>
      <button class="text" data-action="close">Cancel</button><button class="primary" data-action="member-save">Save</button></div>`;
  }

  modalReceipt() {
    return `<div id="receipt-view" class="receipt-view big">Loading…</div>
      <div class="dialog-actions"><span class="grow"></span><button class="primary" data-action="close">Close</button></div>`;
  }

  // ---- events ---------------------------------------------------------------------

  onInput(e) {
    const t = e.target;
    if (t.matches("[data-search]")) {
      this.search = t.value;
      clearTimeout(this._searchTimer);
      this._searchTimer = setTimeout(() => {
        this.renderPage();
        const box = this.$("[data-search]");
        if (box) {
          box.focus();
          box.setSelectionRange(box.value.length, box.value.length);
        }
      }, 250);
      return;
    }
    const path = t.dataset.bind;
    if (!path || !this.modal) return;
    const value = t.type === "checkbox" ? t.checked : t.value;
    const parts = path.split(".");
    let obj = this.modal;
    for (const p of parts.slice(0, -1)) obj = obj[p];
    obj[parts[parts.length - 1]] = value;
    if (this.modal.kind === "expense" || this.modal.kind === "recurring") this.schedulePreview();
    if (this.modal.kind === "payment" && (path === "to" || path === "from")) this.renderModal();
    if (this.modal.kind === "member" && path === "mkind") this.renderModal();
  }

  async onChange(e) {
    const t = e.target;
    if (t.type === "checkbox" && t.dataset.bind) return this.onInput(e);
    const kind = t.dataset.file;
    if (!kind || !t.files?.length) return;
    const file = t.files[0];
    t.value = "";
    if (kind === "statement") return this.importStatement(file);
    if (kind === "scan") {
      this.modal = this.newEditor("expense", { mode: "items", uploading: true });
      this.renderModal();
      await this.attachReceipt(file, true);
    }
    if (kind === "attach") await this.attachReceipt(file, false);
  }

  async attachReceipt(file, autoRead) {
    const ed = this.modal;
    ed.uploading = true;
    this.renderModal();
    try {
      ed.receipt = await this.uploadReceipt(file);
      ed.uploadedNow = [...(ed.uploadedNow || []), ed.receipt];
    } catch (err) {
      this.toast("Upload failed: " + err.message, true);
    }
    ed.uploading = false;
    if (this.modal !== ed) return;
    this.renderModal();
    if (autoRead && ed.receipt && this.s.ai_available) this.readReceipt();
    else if (autoRead && ed.receipt) {
      ed.aiNote = "No AI Task integration is set up, so enter the line items yourself.";
      this.renderModal();
    }
  }

  async uploadReceipt(file) {
    let body = file;
    let type = file.type || "image/jpeg";
    if (type.startsWith("image/") && type !== "image/heic") {
      try {
        body = await shrinkImage(file);
        type = "image/jpeg";
      } catch (_e) {
        /* send the original */
      }
    }
    const res = await this._hass.fetchWithAuth("/api/flatsplit/receipt", {
      method: "POST",
      headers: { "Content-Type": type },
      body,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || res.statusText);
    return data;
  }

  async readReceipt() {
    const ed = this.modal;
    ed.aiBusy = true;
    ed.aiNote = "";
    this.renderModal();
    try {
      const r = await this.ws({ type: "flatsplit/receipt/read", receipt: ed.receipt });
      const everyone = this.people().map((m) => m.id);
      if (!ed.title && r.merchant) ed.title = r.merchant;
      if (r.date) ed.date = r.date;
      if (r.total) ed.totalText = centsText(r.total);
      ed.items = r.items.map((i) => ({ name: i.name, amountText: centsText(i.amount), members: [...everyone] }));
      ed.mode = "items";
      ed.aiNote = `Found ${r.items.length} items. Check them against the receipt, then tap names to assign each item.` +
        (r.item_sum !== r.total ? ` Items add up to ${this.money(r.item_sum)} vs a total of ${this.money(r.total)}.` : "");
    } catch (err) {
      ed.aiNote = "Couldn't read the receipt: " + err.message;
    }
    ed.aiBusy = false;
    if (this.modal === ed) this.renderModal();
  }

  async importStatement(file) {
    const content = await file.text();
    const account = this.$("#st-account")?.value;
    const fmt = this.$("#st-fmt")?.value;
    const msg = { type: "flatsplit/statement/import", account, content, filename: file.name };
    if (fmt) msg.date_format = fmt;
    this.bankFilter = "todo";
    await this.act(msg, (r) => `Imported ${r.import_result.added} new transactions` +
      (r.import_result.duplicates ? ` (${r.import_result.duplicates} already imported)` : ""));
  }

  discardUploads(ed, keep) {
    for (const r of ed?.uploadedNow || []) {
      if (!keep || r.id !== keep.id) this.ws({ type: "flatsplit/receipt/discard", receipt: r }).catch(() => {});
    }
  }

  closeModal() {
    if (this.modal?.kind === "expense") this.discardUploads(this.modal, null);
    this.modal = null;
    this.renderModal();
  }

  async onClick(e) {
    const el = e.target.closest("[data-action]");
    if (!el) return;
    const a = el.dataset.action;
    if (a === "close-overlay") {
      if (e.target === el) this.closeModal();
      return;
    }
    if (el.tagName === "A") e.preventDefault();
    const s = this.s;
    const ed = this.modal;
    const d = el.dataset;

    switch (a) {
      case "tab":
        this.tab = d.tab;
        this.renderPage();
        window.scrollTo(0, 0);
        break;
      case "close":
        this.closeModal();
        break;

      // expenses
      case "exp-new":
        this.modal = this.newEditor("expense");
        this.renderModal();
        break;
      case "exp-quick":
        this.modal = this.newEditor("expense");
        this.renderModal();
        this.$('#modal [data-bind="title"]')?.focus();
        break;
      case "ed-payer":
        ed.payer = d.mid;
        this.renderModal();
        break;
      case "ed-preset":
        ed.mode = "equal";
        ed.members = d.p === "*" ? this.people().map((m) => m.id) : [d.p];
        this.renderModal();
        break;
      case "exp-edit": {
        const exp = s.expenses.find((x) => x.id === d.id);
        if (!exp) return;
        if (!this.canAct()) {
          if (exp.receipt) {
            this.modal = { kind: "receipt", receipt: exp.receipt };
            this.renderModal();
          }
          return;
        }
        this.modal = this.editorFrom("expense", exp);
        this.renderModal();
        break;
      }
      case "exp-save": {
        const keep = ed.receipt;
        const uploads = ed.uploadedNow;
        const res = await this.act({ type: "flatsplit/expense/save", expense: this.payload(ed) }, "Expense saved");
        if (res) this.discardUploads({ uploadedNow: uploads }, keep);
        break;
      }
      case "exp-delete":
        if (confirm(`Delete "${ed.title}"?`)) await this.act({ type: "flatsplit/expense/delete", expense_id: ed.id }, "Expense deleted");
        break;
      case "ed-mode":
        ed.mode = d.mode;
        if (ed.mode === "items" && !ed.items.length) {
          ed.items.push({ name: "", amountText: ed.totalText, members: [...ed.members] });
        }
        this.renderModal();
        break;
      case "ed-toggle":
        ed.members = ed.members.includes(d.mid) ? ed.members.filter((m) => m !== d.mid) : [...ed.members, d.mid];
        this.renderModal();
        break;
      case "item-add":
        ed.items.push({ name: "", amountText: "", members: this.people().map((m) => m.id) });
        this.renderModal();
        this.shadowRoot.querySelectorAll(".item-top input.grow").forEach((x, i, all) => i === all.length - 1 && x.focus());
        break;
      case "item-del":
        ed.items.splice(+d.i, 1);
        this.renderModal();
        break;
      case "item-toggle": {
        const it = ed.items[+d.i];
        it.members = it.members.includes(d.mid) ? it.members.filter((m) => m !== d.mid) : [...it.members, d.mid];
        this.renderModal();
        break;
      }
      case "item-all":
        ed.items[+d.i].members = this.people().map((m) => m.id);
        this.renderModal();
        break;
      case "items-only":
        ed.items.forEach((it) => (it.members = d.mid === "*" ? this.people().map((m) => m.id) : [d.mid]));
        this.renderModal();
        break;
      case "ai-read":
        this.readReceipt();
        break;
      case "receipt-remove":
        ed.receipt = null;
        this.renderModal();
        break;

      // recurring
      case "rec-new":
        this.modal = this.newEditor("recurring");
        this.renderModal();
        break;
      case "rec-edit": {
        const rec = s.recurring.find((x) => x.id === d.id);
        if (!rec || !this.canAct()) return;
        this.modal = this.editorFrom("recurring", rec);
        this.renderModal();
        break;
      }
      case "rec-save":
        await this.act({ type: "flatsplit/recurring/save", recurring: this.payload(ed) }, "Recurring cost saved");
        break;
      case "rec-delete":
        if (confirm(`Delete the recurring cost "${ed.title}"? Expenses it already created stay.`)) {
          await this.act({ type: "flatsplit/recurring/delete", recurring_id: ed.id }, "Recurring cost deleted");
        }
        break;

      // payments
      case "pay-new": {
        const act = this.active().map((m) => m.id);
        const from = d.from || s.me || act[0];
        const to = d.to || act.find((m) => m !== from);
        this.modal = { kind: "payment", from, to, amountText: centsText(+d.amount || 0), date: today(), note: "" };
        this.renderModal();
        break;
      }
      case "pay-save":
        await this.act(
          { type: "flatsplit/payment/add", from: ed.from, to: ed.to, amount: toCents(ed.amountText), date: ed.date, note: ed.note },
          "Payment recorded"
        );
        break;
      case "pay-confirm":
        await this.act({ type: "flatsplit/payment/confirm", payment_id: d.id }, "Payment confirmed");
        break;
      case "pay-delete":
        if (confirm(d.msg || "Delete this payment?")) await this.act({ type: "flatsplit/payment/delete", payment_id: d.id }, "Payment removed");
        break;

      // bank
      case "bank-filter":
        this.bankFilter = d.f;
        this.renderPage();
        break;
      case "tx-expense": {
        const tx = s.transactions.find((x) => x.id === d.id);
        this.modal = this.newEditor("expense", {
          title: tx.description.split(" · ")[0],
          date: tx.date,
          payer: tx.account,
          totalText: centsText(-tx.amount),
          transaction_id: tx.id,
        });
        this.renderModal();
        break;
      }
      case "tx-payment": {
        const other = this.$(`select[data-txother="${d.id}"]`)?.value;
        if (other) await this.act({ type: "flatsplit/transaction/to_payment", transaction_id: d.id, other }, "Recorded as a matched payment");
        break;
      }
      case "tx-reconcile":
        await this.act({ type: "flatsplit/transaction/reconcile", transaction_id: d.id, payment_id: d.pid }, "Payment matched to your bank statement");
        break;
      case "tx-ignore":
        await this.act({ type: "flatsplit/transaction/ignore", transaction_id: d.id, ignored: true });
        break;
      case "tx-restore":
        await this.act({ type: "flatsplit/transaction/ignore", transaction_id: d.id, ignored: false });
        break;
      case "tx-unlink":
        await this.act({ type: "flatsplit/transaction/unlink", transaction_id: d.id }, "Unmatched");
        break;
      case "tx-clear":
        if (confirm("Forget all unmatched and ignored transactions for this account? Matched ones are kept.")) {
          await this.act({ type: "flatsplit/transaction/clear", account: d.acc }, "Transactions forgotten");
        }
        break;

      // members
      case "member-new":
        this.modal = { kind: "member", id: null, name: d.account ? "Flat account" : "", user_id: "", active: true, mkind: d.account ? "account" : "person" };
        this.renderModal();
        break;
      case "member-edit": {
        const m = s.members.find((x) => x.id === d.id);
        this.modal = { kind: "member", id: m.id, name: m.name, user_id: m.user_id || "", active: m.active !== false, mkind: m.kind || "person" };
        this.renderModal();
        break;
      }
      case "member-save":
        await this.act({ type: "flatsplit/member/save", member_id: ed.id, name: ed.name, user_id: ed.mkind === "account" ? null : ed.user_id || null, active: ed.active, kind: ed.mkind }, "Saved");
        break;
      case "member-delete":
        if (confirm(`Remove ${ed.name}? If they have any history they'll be marked inactive instead.`)) {
          await this.act({ type: "flatsplit/member/delete", member_id: ed.id }, "Done");
        }
        break;
    }
  }
}

/** Downscale photos so uploads are quick and AI reading is cheap. */
async function shrinkImage(file, maxSide = 2000) {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  return await new Promise((resolve, reject) =>
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("encode failed"))), "image/jpeg", 0.85)
  );
}

const CSS = `
:host { display:block; min-height:100vh; background:var(--primary-background-color); color:var(--primary-text-color);
  font-family:var(--paper-font-body1_-_font-family, Roboto, sans-serif); --gap:12px; }
.toolbar { display:flex; align-items:center; height:56px; padding:0 12px; background:var(--app-header-background-color, var(--primary-color));
  color:var(--app-header-text-color, white); font-size:20px; position:sticky; top:0; z-index:2; }
.toolbar .title { margin-left:8px; }
.tabs { display:flex; gap:4px; overflow-x:auto; padding:8px 12px 0; border-bottom:1px solid var(--divider-color); background:var(--card-background-color); }
.tab { background:none; border:none; padding:10px 14px; color:var(--secondary-text-color); font-size:14px; cursor:pointer; border-bottom:2px solid transparent; white-space:nowrap; }
.tab.on { color:var(--primary-color); border-bottom-color:var(--primary-color); font-weight:500; }
.badge { background:var(--error-color, #db4437); color:#fff; border-radius:10px; font-size:11px; padding:1px 6px; margin-left:6px; }
.content { max-width:860px; margin:0 auto; padding:var(--gap); }
.loading, .pad { padding:16px; }
.card { background:var(--card-background-color); border-radius:var(--ha-card-border-radius, 12px); box-shadow:var(--ha-card-box-shadow, 0 1px 3px rgba(0,0,0,.15));
  padding:12px 16px; margin-bottom:var(--gap); }
.card.warn { border-left:4px solid var(--warning-color, #ffa600); }
.card.error { border-left:4px solid var(--error-color); }
.card.hero .big { font-size:24px; margin:8px 0; }
h2 { margin:4px 0 12px; font-size:20px; font-weight:500; } h3 { margin:8px 0; font-size:16px; font-weight:500; }
.row { display:flex; align-items:center; gap:10px; padding:10px 0; border-bottom:1px solid var(--divider-color); }
.row:last-child { border-bottom:none; }
.row.click { cursor:pointer; } .row.click:hover { background:var(--secondary-background-color); }
.grow { flex:1; min-width:0; }
.date { width:96px; flex-shrink:0; color:var(--secondary-text-color); font-size:13px; }
.amt { text-align:right; white-space:nowrap; }
.muted { color:var(--secondary-text-color); } .small { font-size:12px; }
.pos { color:var(--success-color, #43a047); } .neg { color:var(--error-color, #db4437); } .warn-text { color:var(--warning-color, #ffa600); }
button, .button { font:inherit; font-size:14px; border-radius:8px; border:1px solid var(--divider-color); background:var(--card-background-color);
  color:var(--primary-text-color); padding:8px 14px; cursor:pointer; display:inline-flex; align-items:center; gap:6px; }
button.primary, .button.primary { background:var(--primary-color); border-color:var(--primary-color); color:var(--text-primary-color, #fff); }
button.text { border:none; background:none; color:var(--primary-color); padding:8px; }
button.danger { color:var(--error-color); }
button.small { padding:4px 10px; font-size:13px; }
button.icon { border:none; background:none; padding:4px 8px; color:var(--secondary-text-color); }
button:disabled { opacity:.6; cursor:default; }
.actions { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin:8px 0 var(--gap); }
.chips { display:flex; flex-wrap:wrap; gap:6px; margin:6px 0; }
.chip { border-radius:16px; padding:5px 12px; font-size:13px; }
.chip.small { padding:3px 9px; font-size:12px; }
.chip.on { background:var(--primary-color); color:var(--text-primary-color, #fff); border-color:var(--primary-color); }
.tag { font-size:11px; border-radius:6px; padding:1px 6px; background:var(--secondary-background-color); color:var(--secondary-text-color); }
.tag.warn, .tag.pending { background:var(--warning-color, #ffa600); color:#fff; }
.tag.confirmed { background:var(--success-color, #43a047); color:#fff; }
.tag.reconciled { background:var(--info-color, #039be5); color:#fff; }
input, select { font:inherit; font-size:15px; padding:8px; border-radius:6px; border:1px solid var(--divider-color);
  background:var(--input-fill-color, var(--secondary-background-color)); color:var(--primary-text-color); box-sizing:border-box; }
input.search { width:100%; margin:4px 0 8px; }
.form-row { display:flex; flex-wrap:wrap; gap:10px; margin:8px 0; align-items:flex-end; }
.form-row label { display:flex; flex-direction:column; gap:4px; font-size:13px; color:var(--secondary-text-color); }
.form-row label.grow input, .form-row label.grow select { width:100%; }
input.money { width:110px; text-align:right; }
.inline-field { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:4px 0; max-width:320px; }
.inline-field input { width:110px; text-align:right; }
.check { display:flex; gap:8px; align-items:center; margin:8px 0; }
.items .item { border:1px solid var(--divider-color); border-radius:8px; padding:8px; margin:6px 0; }
.item-top { display:flex; gap:6px; align-items:center; }
.item-top input.grow { min-width:0; }
.preview { background:var(--secondary-background-color); border-radius:8px; padding:10px; margin:10px 0; }
.shares { display:grid; grid-template-columns:repeat(auto-fill, minmax(160px, 1fr)); gap:4px 16px; }
.shares div { display:flex; justify-content:space-between; }
.receipt { margin-bottom:8px; }
.receipt-view img { max-width:100%; max-height:260px; border-radius:8px; display:block; }
.receipt-view.big img { max-height:75vh; }
.tx { border-bottom:1px solid var(--divider-color); padding-bottom:6px; }
.tx .row { border-bottom:none; padding-bottom:2px; }
.tx-actions { display:flex; flex-wrap:wrap; gap:6px; align-items:center; padding-left:106px; }
.inline { display:inline-flex; gap:4px; align-items:center; }
.inline select { padding:4px; font-size:13px; }
.suggest { margin:2px 0 4px 106px; padding:6px 10px; border-radius:8px; background:var(--secondary-background-color); font-size:13px; display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
.overlay { position:fixed; inset:0; background:rgba(0,0,0,.45); z-index:10; display:flex; align-items:flex-start; justify-content:center; overflow:auto; }
.dialog { background:var(--card-background-color); border-radius:12px; padding:16px 20px; margin:5vh 12px; width:100%; max-width:640px;
  max-height:88vh; overflow:auto; box-sizing:border-box; }
.dialog-actions { display:flex; gap:8px; align-items:center; margin-top:16px; position:sticky; bottom:-16px; background:var(--card-background-color); padding:10px 0; }
details summary { cursor:pointer; color:var(--secondary-text-color); margin:8px 0; }
.toast { position:fixed; bottom:24px; left:50%; transform:translateX(-50%); background:#323232; color:#fff; padding:10px 18px; border-radius:8px; z-index:20; max-width:90vw; }
.toast.bad { background:var(--error-color, #db4437); }
code { font-size:12px; }
.tiles { display:grid; grid-template-columns:repeat(auto-fill, minmax(145px, 1fr)); gap:8px; }
.tile { border:1px solid var(--divider-color); border-radius:10px; padding:10px 12px; }
.tile.acct { background:var(--secondary-background-color); }
.tile-name { font-weight:500; }
.tile-amt { font-size:22px; margin:4px 0 0; }
.payer { margin:6px 0 4px; }
.presets { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin:4px 0 8px; }
@media (max-width:600px) {
  .date { width:64px; font-size:12px; }
  .tx-actions, .suggest { padding-left:0; margin-left:0; }
  .dialog { margin:0; max-height:100vh; height:100%; border-radius:0; }
}
`;

customElements.define("flatsplit-panel", FlatSplitPanel);
