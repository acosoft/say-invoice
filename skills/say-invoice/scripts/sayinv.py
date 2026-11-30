#!/usr/bin/env python3
"""say-invoice engine: numbering, totals, validation and PDF rendering.

The conversation (Claude) decides *what* goes on a document; this script makes the
mechanical parts deterministic: the next number, the arithmetic, the checks and
the PDF. Standard library only.

Workspace layout (the folder the user runs Claude Code in):

    say-invoice.json          config (issuer, payment details, numbering, ...)
    clauses/<id>.md           reusable tax clauses (e.g. VAT exemption wording)
    templates/document.html   the user's own copy of the PDF template, free to edit
    drafts/                   work in progress, safe to delete
    <YYYY>/invoices/<no>.json + .pdf
    <YYYY>/quotes/<no>.json   + .pdf

One year is one folder: a fiscal year can be archived or handed over on its own.

Commands (run `sayinv.py <command> -h` for options):

    setup         create the workspace (config + folders) in the current folder
    status        what is configured, what is still missing
    missing       what is still missing, as numbered steps for a step-by-step setup
    labels        every document label (English text) and which ones the language still lacks
    config set    set one config value, validated (issuer.name, currency, payment.iban, ...)
    template      which PDF template is in use; --copy puts an editable copy in the workspace
    next-number   the number the next invoice/quote would get
    fx            exchange rate from the ECB reference rates
    totals        compute totals of a draft (no files written)
    preview       render a draft to drafts/<name>.pdf with a DRAFT watermark
    issue         assign the number, freeze the data, write JSON + PDF
    from-quote    start an invoice draft from an issued quote
    render        re-render the PDF of an issued document from its JSON
    list          list issued documents
    export        dump config, clauses and issued documents as one JSON bundle
    import        load such a bundle into a workspace (claude.ai chat, ledger files)
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

CONFIG_NAME = "say-invoice.json"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = PLUGIN_ROOT / "templates" / "document.html"   # shipped with the plugin
TEMPLATE_REL = "templates/document.html"                 # the user's own copy, in the workspace
TEMPLATE_STAMP_REL = "templates/.source.json"            # which shipped template it was copied from
FOLDERS = {"invoice": "invoices", "quote": "quotes"}
DEFAULT_NUMBERING = {"invoice": "INV-{YYYY}-{NNNN}", "quote": "Q-{YYYY}-{NNNN}"}
CENT = Decimal("0.01")


class UserError(Exception):
    """A problem the user (or Claude) must fix; printed without a traceback."""


# --------------------------------------------------------------------------- utils

def die(msg: str) -> None:
    raise UserError(msg)


def emit(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def dec(value, field: str) -> Decimal:
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        die(f"{field}: '{value}' is not a number")
    if not d.is_finite():
        die(f"{field}: '{value}' is not a finite number")
    return d


def money(d: Decimal) -> Decimal:
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


# Document labels per language. Other languages: set "language" plus "labels" (any keys below)
# in the config; missing keys fall back to English.
LABELS = {
    "en": {"invoice": "Invoice", "quote": "Quote", "invoice_date": "Invoice date",
           "quote_date": "Quote date", "supply_date": "Date of supply",
           "due_date": "Payment due date", "valid_until": "Valid until", "reference": "Reference",
           "description": "Description", "qty": "Qty", "amount": "Amount", "subtotal": "Subtotal",
           "tax": "Tax", "total_excl": "Total excl. tax", "total_tax": "Total tax",
           "total_due": "Total Due", "total": "Total", "exchange_rate": "Exchange rate",
           "draft": "DRAFT", "account_holder": "Account holder", "bank": "Bank", "iban": "IBAN",
           "swift": "SWIFT/BIC", "account_number": "Account no.", "routing": "Routing no.",
           "ph_short_name": "Short business name", "ph_name": "Full legal business name",
           "ph_address": "Business address", "ph_tax_id": "number", "tax_id": "Tax ID",
           "ph_buyer_name": "Buyer name", "ph_buyer_address": "Buyer address",
           "ph_payment": "Payment instructions (bank account, IBAN …)",
           "payment_method": "Payment method", "cash": "Cash"},
    "hr": {"invoice": "Račun", "quote": "Ponuda", "invoice_date": "Datum računa",
           "quote_date": "Datum ponude", "supply_date": "Datum isporuke",
           "due_date": "Datum dospijeća", "valid_until": "Vrijedi do", "reference": "Referenca",
           "description": "Opis", "qty": "Kol.", "amount": "Iznos", "subtotal": "Osnovica",
           "tax": "PDV", "total_excl": "Ukupno bez PDV-a", "total_tax": "Ukupno PDV",
           "total_due": "Ukupno za platiti", "total": "Ukupno", "exchange_rate": "Tečaj",
           "draft": "NACRT", "account_holder": "Vlasnik računa", "bank": "Banka", "iban": "IBAN",
           "swift": "SWIFT/BIC", "account_number": "Broj računa", "routing": "Routing no.",
           "ph_short_name": "Skraćeni naziv obrta", "ph_name": "Puni naziv obrta",
           "ph_address": "Adresa obrta", "ph_tax_id": "broj", "tax_id": "OIB",
           "ph_buyer_name": "Naziv kupca", "ph_buyer_address": "Adresa kupca",
           "ph_payment": "Upute za plaćanje (račun, IBAN …)",
           "payment_method": "Način plaćanja", "cash": "Gotovina"},
}
# number style per language: (thousands separator, decimal separator)
NUMBER_STYLE = {"en": (",", "."), "hr": (".", ",")}
LOCALE = {"lang": "en", "labels": LABELS["en"], "number_style": NUMBER_STYLE["en"]}


def set_locale(cfg: dict) -> None:
    lang = str(cfg.get("language") or "en").lower()
    LOCALE["lang"] = lang
    LOCALE["labels"] = {**LABELS["en"], **LABELS.get(lang, {}), **(cfg.get("labels") or {})}
    ns = cfg.get("number_style") or {}
    base = NUMBER_STYLE.get(lang, NUMBER_STYLE["en"])
    LOCALE["number_style"] = (ns.get("thousands", base[0]), ns.get("decimal", base[1]))


def label_gaps(cfg: dict) -> dict:
    """For a language that is not built in: the label keys still falling back to English, and
    whether the number and date style were set. Empty lists for a built-in language."""
    lang = str(cfg.get("language") or "en").lower()
    if lang in LABELS:
        return {"untranslated": [], "unset": []}
    given = cfg.get("labels") or {}
    return {"untranslated": [k for k in LABELS["en"] if not str(given.get(k, "")).strip()],
            "unset": [k for k in ("number_style", "date_format") if not cfg.get(k)]}


def L(key: str) -> str:
    return LOCALE["labels"][key]


def fmt_money(d: Decimal, currency: str) -> str:
    thousands, decimal = LOCALE["number_style"]
    s = f"{d:,.2f}".replace(",", "\0").replace(".", decimal).replace("\0", thousands)
    return f"{s} {currency}"


def fmt_qty(d: Decimal) -> str:
    s = f"{d.normalize():f}"
    return s


def parse_date(s: str, field: str) -> dt.date:
    try:
        return dt.date.fromisoformat(s)
    except (TypeError, ValueError):
        die(f"{field}: '{s}' is not a date in YYYY-MM-DD form")


def find_root(start: Path) -> Path:
    for p in [start, *start.parents]:
        if (p / CONFIG_NAME).is_file():
            return p
    die(f"No {CONFIG_NAME} found in {start} or any parent folder. "
        "Run 'setup' in the folder where the invoices should live.")


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        die(f"File not found: {path}")
    except json.JSONDecodeError as e:
        die(f"{path} is not valid JSON: {e}")


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_config(root: Path) -> dict:
    return load_json(root / CONFIG_NAME)


# ------------------------------------------------------------------------- clauses

def read_clause(root: Path, clause_id: str) -> dict:
    """clauses/<id>.md: optional '---' frontmatter (key: value), then the printed text."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", clause_id or ""):
        die(f"tax_clause '{clause_id}' must be a lowercase slug like 'eu-reverse-charge'")
    path = root / "clauses" / f"{clause_id}.md"
    if not path.is_file():
        die(f"tax_clause '{clause_id}' has no file {path.relative_to(root)}. "
            "Create it (with its legal basis) before using it.")
    raw = path.read_text(encoding="utf-8")
    meta: dict = {}
    body = raw
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", raw, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        body = m.group(2)
    text = body.strip()
    if not text:
        die(f"{path.relative_to(root)} has no text to print on the document")
    return {"id": clause_id, "text": text, **meta}


# ----------------------------------------------------------------------- numbering

def number_regex(pattern: str) -> tuple[re.Pattern, bool]:
    m = re.search(r"\{(N+)\}", pattern)
    if not m:
        die(f"Numbering pattern '{pattern}' needs a sequence token like {{NNNN}}")
    rx, pos = "", 0
    for tok in re.finditer(r"\{(YYYY|YY|N+)\}", pattern):
        rx += re.escape(pattern[pos:tok.start()])
        t = tok.group(1)
        rx += r"(?P<y4>\d{4})" if t == "YYYY" else r"(?P<y2>\d{2})" if t == "YY" else r"(?P<seq>\d+)"
        pos = tok.end()
    rx += re.escape(pattern[pos:])
    per_year = "{YYYY}" in pattern or "{YY}" in pattern
    return re.compile(f"^{rx}$"), per_year


def format_number(pattern: str, seq: int, year: int) -> str:
    out = pattern.replace("{YYYY}", f"{year:04d}").replace("{YY}", f"{year % 100:02d}")
    return re.sub(r"\{(N+)\}", lambda m: str(seq).zfill(len(m.group(1))), out)


def year_folder(root: Path, doc_type: str, year: int) -> Path:
    """Issued documents live in <YYYY>/<type>/, so one fiscal year is one folder."""
    return root / f"{year:04d}" / FOLDERS[doc_type]


def type_folders(root: Path, doc_type: str) -> list[Path]:
    """Every year's folder for this document type, oldest first."""
    return sorted(p / FOLDERS[doc_type] for p in root.glob("[0-9][0-9][0-9][0-9]")
                  if (p / FOLDERS[doc_type]).is_dir())


def issued_docs(root: Path, doc_type: str) -> list[dict]:
    docs = []
    for folder in type_folders(root, doc_type):
        for p in sorted(folder.glob("*.json")):
            d = load_json(p)
            d["_path"] = str(p.relative_to(root))
            docs.append(d)
    return docs


def next_number(root: Path, cfg: dict, doc_type: str, issue_date: dt.date) -> str:
    pattern = cfg.get("numbering", {}).get(doc_type) or DEFAULT_NUMBERING[doc_type]
    rx, per_year = number_regex(pattern)
    seqs = []
    for d in issued_docs(root, doc_type):
        m = rx.match(str(d.get("number", "")))
        if not m:
            continue
        if per_year:
            y = d.get("issue_date", "")[:4]
            if y != f"{issue_date.year:04d}":
                continue
        seqs.append(int(m.group("seq")))
    return format_number(pattern, (max(seqs) + 1) if seqs else 1, issue_date.year)


# ---------------------------------------------------------------------------- fx

ECB_DAILY = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
ECB_90D = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"


def fetch(url: str) -> bytes:
    """urllib first; fall back to curl (some Python installs lack CA certificates)."""
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.read()
    except Exception as first:
        curl = shutil.which("curl")
        if curl:
            r = subprocess.run([curl, "-fsSL", "--max-time", "20", url], capture_output=True)
            if r.returncode == 0 and r.stdout:
                return r.stdout
        die(f"Could not fetch {url}: {first}")


def ecb_rates(on: dt.date | None) -> tuple[str, dict]:
    url = ECB_DAILY if on is None else ECB_90D
    try:
        tree = ET.fromstring(fetch(url))
    except ET.ParseError as e:
        die(f"ECB response from {url} is not valid XML: {e}")
    days = {}
    for cube in tree.iter():
        if cube.tag.endswith("Cube") and "time" in cube.attrib:
            days[cube.attrib["time"]] = {c.attrib["currency"]: Decimal(c.attrib["rate"]) for c in cube}
    if not days:
        die("ECB response contained no rates")
    if on is None:
        day = max(days)
    else:
        candidates = [d for d in days if d <= on.isoformat()]
        if not candidates:
            die(f"No ECB rate on or before {on} within the last 90 days")
        day = max(candidates)
    rates = dict(days[day])
    rates["EUR"] = Decimal(1)
    return day, rates


HNB_API = "https://api.hnb.hr/tecajn-eur/v3"


def hnb_rates(on: dt.date | None, currencies: set[str], max_back: int = 7) -> tuple[str, dict]:
    """Croatian National Bank middle rates (units of currency per 1 EUR, like the ECB).
    Walks back to the last published day for weekends/holidays."""
    d = on or dt.date.today()
    for _ in range(max_back + 1):
        rates = {"EUR": Decimal(1)}
        for c in currencies - {"EUR"}:
            data = json.loads(fetch(f"{HNB_API}?valuta={c}&datum-primjene={d.isoformat()}") or b"[]")
            if not data:
                break
            rates[c] = Decimal(data[0]["srednji_tecaj"].replace(".", "").replace(",", "."))
        else:
            return d.isoformat(), rates
        d -= dt.timedelta(days=1)
    die(f"HNB has no rate within {max_back} days before {on or dt.date.today()}")


PROVIDERS = {
    "ecb": ("ECB euro foreign exchange reference rates", lambda on, cur: ecb_rates(on)),
    "hnb": ("HNB middle exchange rate (srednji tečaj)", hnb_rates),
}


def cmd_fx(args) -> None:
    src, dst = args.base.upper(), args.to.upper()
    if args.source not in PROVIDERS:
        die(f"No built-in provider '{args.source}' (have: {', '.join(PROVIDERS)}). Take the rate "
            "from the official source of the user's fx rule and enter it with that source.")
    label, provider = PROVIDERS[args.source]
    day, rates = provider(parse_date(args.date, "--date") if args.date else None, {src, dst})
    for c in (src, dst):
        if c not in rates:
            die(f"{label} has no rate for {c}")
    rate = (rates[dst] / rates[src]).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    emit({"from": src, "to": dst, "rate": str(rate), "date": day, "source": label,
          "provider": args.source})


# ----------------------------------------------------------------------- totals

def fx_rate(doc: dict, src: str, dst: str) -> tuple[Decimal, dict]:
    for f in doc.get("fx", []):
        a, b = str(f.get("from", "")).upper(), str(f.get("to", "")).upper()
        if a == src and b == dst:
            return dec(f.get("rate"), f"fx {a}->{b} rate"), f
    die(f"Item priced in {src} but the document is in {dst}: add an fx entry "
        f'{{"from": "{src}", "to": "{dst}", "rate": ..., "date": ..., "source": ...}}')


def compute(doc: dict) -> dict:
    cur = doc["currency"]
    lines, groups, used_fx = [], {}, {}
    for i, it in enumerate(doc["items"], 1):
        qty = dec(it.get("quantity"), f"item {i} quantity")
        price = dec(it.get("unit_price"), f"item {i} unit_price")
        rate = dec(it.get("tax_rate"), f"item {i} tax_rate")
        icur = str(it.get("currency") or cur).upper()
        amount = money(qty * price)
        converted = amount
        if icur != cur:
            r, f = fx_rate(doc, icur, cur)
            converted = money(amount * r)
            used_fx[(icur, cur)] = f
        lines.append({"amount_item_currency": str(amount), "item_currency": icur,
                      "amount": str(converted)})
        groups.setdefault(rate, Decimal(0))
        groups[rate] += converted
    tax_lines, net, tax = [], Decimal(0), Decimal(0)
    for rate in sorted(groups):
        base = groups[rate]
        t = money(base * rate / 100)
        net += base
        tax += t
        tax_lines.append({"rate": str(rate.normalize()), "base": str(base), "tax": str(t)})
    return {"lines": lines, "tax": tax_lines, "net": str(net), "tax_total": str(tax),
            "total": str(net + tax), "currency": cur,
            "fx_used": [f"{a}->{b}" for a, b in used_fx]}


# --------------------------------------------------------------------- validation

PAYMENT_METHODS = ("transfer", "cash")


def is_retail(doc: dict) -> bool:
    """A retail customer (end consumer): nothing about the buyer is printed or required."""
    return bool((doc.get("buyer") or {}).get("retail"))


def fill_defaults(doc: dict, cfg: dict, today: dt.date) -> dict:
    doc = dict(doc)
    doc.setdefault("type", "invoice")
    if doc["type"] not in FOLDERS:
        die(f"type must be 'invoice' or 'quote', not '{doc['type']}'")
    doc.setdefault("issue_date", today.isoformat())
    cur = doc.get("currency") or cfg.get("currency")
    if not cur:
        die("No currency: set 'currency' on the document or in the config")
    doc["currency"] = str(cur).upper()
    issue = parse_date(doc["issue_date"], "issue_date")
    defaults = cfg.get("defaults", {})
    doc.setdefault("payment_method", "transfer")
    if doc["payment_method"] not in PAYMENT_METHODS:
        die(f"payment_method must be one of {', '.join(PAYMENT_METHODS)}, not '{doc['payment_method']}'")
    # a cash invoice is paid on the spot: it has no due date
    if doc["type"] == "invoice" and doc["payment_method"] != "cash" and not doc.get("due_date") and defaults.get("payment_terms_days") is not None:
        doc["due_date"] = (issue + dt.timedelta(days=int(defaults["payment_terms_days"]))).isoformat()
    if doc["type"] == "quote" and not doc.get("valid_until") and defaults.get("quote_valid_days") is not None:
        doc["valid_until"] = (issue + dt.timedelta(days=int(defaults["quote_valid_days"]))).isoformat()
    doc["seller"] = {"issuer": cfg.get("issuer", {}), "payment": cfg.get("payment", {})}
    if doc.get("fx") and not cfg.get("fx_rule"):
        die("Foreign currency on the document but no fx_rule in the config: establish which rate "
            "source the law of the seller's country prescribes (see the skill), then save fx_rule")
    doc["_fx_rule"] = cfg.get("fx_rule") or {}
    return doc


def validate(doc: dict, root: Path, draft: bool = False) -> list[dict]:
    """Problems that block issuing. A draft (preview) may still lack seller, buyer and payment
    data; those places stay empty and are reported as "missing" instead."""
    problems = []

    def need(cond, msg):
        if not cond:
            problems.append(msg)

    seller = doc["seller"]["issuer"]
    buyer = doc.get("buyer") or {}
    if not draft:
        need(seller.get("name"), "config: issuer.name is missing")
        need(seller.get("address"), "config: issuer.address is missing")
        need(seller.get("short_name"), "config: issuer.short_name is missing - ask which name to "
                                       "show large in the header (it may be the same as the full name)")
        if not is_retail(doc):
            need(buyer.get("name"), "buyer.name is missing (or mark a retail customer: "
                                    "\"buyer\": {\"retail\": true})")
    items = doc.get("items") or []
    need(items, "no items")
    for i, it in enumerate(items, 1):
        need(str(it.get("description", "")).strip(), f"item {i}: description is missing")
        for k in ("quantity", "unit_price"):
            need(it.get(k) is not None, f"item {i}: {k} is missing")
        if it.get("tax_rate") is None:
            problems.append(f"item {i}: tax_rate not set - ask the user which rate applies")
        else:
            r = dec(it["tax_rate"], f"item {i} tax_rate")
            need(Decimal(0) <= r <= Decimal(100), f"item {i}: tax_rate must be 0-100")
            if r == 0:
                need(it.get("tax_clause"),
                     f"item {i}: 0% tax needs a tax_clause (the legal basis printed on the document)")
        if it.get("quantity") is not None:
            need(dec(it["quantity"], f"item {i} quantity") > 0, f"item {i}: quantity must be > 0")
    rule = doc.get("_fx_rule") or {}
    for f in doc.get("fx", []):
        for k in ("from", "to", "rate", "date", "source"):
            need(f.get(k), f"fx entry {f}: '{k}' is missing")
        if rule.get("provider") and f.get("provider") != rule["provider"] and not f.get("override_reason"):
            problems.append(f"fx {f.get('from')}->{f.get('to')}: the user's fx rule says provider "
                            f"'{rule['provider']}' ({rule.get('legal_basis', 'see config')}); use it, "
                            "or set override_reason if the user explicitly chose another rate")
    for d in ("issue_date", "due_date", "valid_until", "supply_date"):
        if doc.get(d):
            parse_date(doc[d], d)
    cash = doc.get("payment_method") == "cash"
    if cash and doc.get("due_date"):
        problems.append("a cash invoice has no due date - remove due_date")
    if doc["type"] == "invoice" and not cash and doc["seller"]["payment"] == {} and not draft:
        problems.append("config: payment details are missing (how should the buyer pay?)")
    clause_ids = {it.get("tax_clause") for it in items if it.get("tax_clause")}
    for c in sorted(clause_ids):
        try:
            read_clause(root, c)
        except UserError as e:
            problems.append(str(e))
    if not problems:
        compute(doc)  # raises on missing fx etc.
    return problems


# -------------------------------------------------------------------------- render

def browser_path() -> str:
    for var in ("SAY_INVOICE_BROWSER", "CHROME_PATH"):  # CHROME_PATH is set in Claude Code cloud VMs
        if os.environ.get(var):
            return os.environ[var]
    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    # claude.ai chat sandbox: Playwright's Chromium builds. The headless shell comes first:
    # full Chromium can hang there without a display.
    for pat in ("chromium_headless_shell-*/chrome-*/chrome-headless-shell",
                "chromium_headless_shell-*/chrome-*/headless_shell",
                "chromium-*/chrome-linux*/chrome"):
        hits = sorted(Path("/opt/pw-browsers").glob(pat)) if Path("/opt/pw-browsers").is_dir() else []
        if hits:
            return str(hits[-1])
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                 "microsoft-edge", "brave-browser", "chrome", "msedge"):
        p = shutil.which(name)
        if p:
            return p
    die("No Chrome/Edge/Brave/Chromium found to render the PDF. Install one, or set "
        "SAY_INVOICE_BROWSER to its executable path.")


def esc(s) -> str:
    return html.escape(str(s or ""))


def lines_html(lines) -> str:
    if isinstance(lines, str):
        lines = lines.splitlines()
    return "<br>".join(esc(x) for x in lines if str(x).strip())


def fmt_date(s: str | None, cfg: dict) -> str:
    if not s:
        return ""
    d = parse_date(s, "date")
    if cfg.get("date_format"):
        return d.strftime(cfg["date_format"]).lstrip("0")
    if LOCALE["lang"] == "en":
        return d.strftime("%d %b %Y").lstrip("0")
    return f"{d.day}.{d.month}.{d.year}."  # Croatian style: 30.11.2026., no spaces


def one_line(lines) -> str:
    if isinstance(lines, str):
        lines = lines.splitlines()
    return ", ".join(str(x).strip() for x in lines if str(x).strip())


def ids_line(p: dict, tax_label: str) -> str:
    """Tax ID, contacts and any extra identifiers (e.g. {"Wisetag": "@name"}) on one line."""
    ids = []
    if p.get("tax_id"):
        ids.append(f'{p.get("tax_id_label") or tax_label}: {p["tax_id"]}')
    ids += [str(p[k]) for k in ("email", "phone", "website") if p.get(k)]
    extra = p.get("extra") or {}
    ids += [f"{k}: {v}" for k, v in extra.items() if str(v).strip()]
    return ", ".join(ids)


def issuer_lines(p: dict, tax_label: str) -> list[str]:
    """Small print under the issuer's name: address on one line, then ids/contacts."""
    out = [esc(one_line(p["address"]))] if p.get("address") else []
    ids = ids_line(p, tax_label)
    return out + ([esc(ids)] if ids else [])


def buyer_lines(p: dict, tax_label: str) -> list[str]:
    """Buyer block: name, each address line on its own line, then the tax ID (if any). A retail
    customer gets an empty block - not even a "retail customer" line."""
    if p.get("retail"):
        return []
    addr = p.get("address") or []
    if isinstance(addr, str):
        addr = addr.splitlines()
    out = [esc(p.get("name"))] + [esc(a) for a in addr if str(a).strip()]
    ids = ids_line(p, tax_label)
    return out + ([esc(ids)] if ids else [])


def logo_html(root: Path, issuer: dict) -> str:
    logo = issuer.get("logo")
    if not logo:
        return ""
    path = (root / logo) if not Path(logo).is_absolute() else Path(logo)
    if not path.is_file():
        die(f"Logo file not found: {logo}")
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    data = base64.b64encode(path.read_bytes()).decode()
    return f'<img class="logo" src="data:{mime};base64,{data}" alt="">'


def template_path(root: Path) -> Path:
    """The workspace's own copy if it has one, otherwise the template shipped with the plugin.
    A plugin update replaces only the shipped one, so edits to the copy survive it."""
    own = root / TEMPLATE_REL
    return own if own.is_file() else TEMPLATE


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def plugin_version() -> str:
    try:
        manifest = PLUGIN_ROOT.parent.parent / ".claude-plugin" / "plugin.json"
        return json.loads(manifest.read_text(encoding="utf-8")).get("version", "")
    except (OSError, json.JSONDecodeError):
        return ""


def stamp_template(root: Path, source: str) -> None:
    """Record where the workspace's copy came from: its own hash (to see later edits) and the
    hash of the template the plugin shipped at that moment (to see plugin-side changes)."""
    write_json(root / TEMPLATE_STAMP_REL,
               {"source": source, "sha256": sha256_of(root / TEMPLATE_REL),
                "plugin_template_sha256": sha256_of(TEMPLATE),
                "plugin_version": plugin_version(), "written": dt.date.today().isoformat()})


def copy_template(root: Path) -> Path:
    """Copy the shipped template into the workspace and record what it was copied from."""
    own = root / TEMPLATE_REL
    own.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(TEMPLATE, own)
    stamp_template(root, "plugin")
    return own


def write_template(root: Path, html: str, source: str) -> Path:
    """Install a template that came from outside the plugin (an export bundle, the chat
    register). Same place as the copy, so rendering picks it up unchanged."""
    own = root / TEMPLATE_REL
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text(html, encoding="utf-8")
    stamp_template(root, source)
    return own


def placeholders_in(path: Path) -> set:
    return set(re.findall(r"\{\{(\w+)\}\}", path.read_text(encoding="utf-8")))


def template_state(root: Path) -> dict:
    """Which template renders this workspace's documents, whether the user changed it, and
    whether the plugin has since shipped a different one. Nothing is ever overwritten here."""
    own = root / TEMPLATE_REL
    if not own.is_file():
        return {"in_use": "plugin", "path": str(TEMPLATE),
                "hint": "run 'template --copy' to get an editable copy in the workspace"}
    stamp = {}
    if (root / TEMPLATE_STAMP_REL).is_file():
        try:
            stamp = json.loads((root / TEMPLATE_STAMP_REL).read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    state = {"in_use": "workspace", "path": str(own),
             "source": stamp.get("source", "unknown"),
             "from_plugin_version": stamp.get("plugin_version", ""),
             "edited_since": bool(stamp.get("sha256")) and sha256_of(own) != stamp["sha256"],
             "plugin_ships_a_newer_template":
                 stamp.get("source") == "plugin"
                 and bool(stamp.get("plugin_template_sha256"))
                 and stamp["plugin_template_sha256"] != sha256_of(TEMPLATE)}
    missing = placeholders_in(TEMPLATE) - placeholders_in(own)
    if missing:
        state["missing_placeholders"] = sorted(missing)
        state["warning"] = ("the copy has no place for data the plugin now renders; add these "
                            "placeholders to it, or start over from the shipped template")
    return state


def build_html(doc: dict, root: Path, cfg: dict, draft: bool) -> str:
    t = compute(doc)
    cur = doc["currency"]
    issuer, payment = doc["seller"]["issuer"], doc["seller"]["payment"]
    is_inv = doc["type"] == "invoice"
    set_locale(cfg)
    tax_label = cfg.get("tax_id_label") or L("tax_id")
    title = L("invoice") if is_inv else L("quote")
    draft_word = L("draft")

    meta = [(L("invoice_date") if is_inv else L("quote_date"), fmt_date(doc.get("issue_date"), cfg))]
    if doc.get("supply_date"):
        meta.append((L("supply_date"), fmt_date(doc["supply_date"], cfg)))
    if is_inv and doc.get("due_date"):
        meta.append((L("due_date"), fmt_date(doc["due_date"], cfg)))
    cash = is_inv and doc.get("payment_method") == "cash"
    if cash:
        meta.append((L("payment_method"), L("cash")))
    if not is_inv and doc.get("valid_until"):
        meta.append((L("valid_until"), fmt_date(doc["valid_until"], cfg)))
    if doc.get("reference"):
        meta.append((L("reference"), doc["reference"]))
    # any further label/value pairs the user wants under the dates, in their order
    fields = doc.get("fields") or {}
    meta += [(k, v) for k, v in (fields.items() if isinstance(fields, dict) else fields) if str(v).strip()]

    # Items grouped by tax rate (first appearance order). Each group ends with its subtotal and
    # tax; with one rate that is simply Subtotal / Tax (25%), as on a typical invoice.
    tax_name = cfg.get("tax_name") or L("tax")
    by_rate = {Decimal(g["rate"]): g for g in t["tax"]}
    order, members = [], {}
    for it, ln in zip(doc["items"], t["lines"]):
        r = dec(it["tax_rate"], "tax_rate")
        if r not in members:
            order.append(r)
            members[r] = []
        members[r].append((it, ln))

    def money_td(v, cls="num"):
        return f"<td class='{cls}'>{esc(fmt_money(Decimal(v), cur))}</td>"

    def sum_row(label, value, cls):
        return f"<tr class='{cls}'><td colspan='2'>{esc(label)}</td>{money_td(value)}</tr>"

    rows = []
    multi = len(order) > 1
    for r in order:
        g = by_rate[r]
        rate = f"{r.normalize():f}"
        for it, ln in members[r]:
            qty = dec(it["quantity"], "quantity")
            details = f"<div class='sub'>{lines_html(it['details'])}</div>" if it.get("details") else ""
            rows.append(
                "<tr class='item'>"
                f"<td>{esc(it['description'])}{details}</td>"
                f"<td class='num'>{esc(fmt_qty(qty))}</td>"  # unit shows in the price line
                f"{money_td(ln['amount'])}</tr>")
        rows.append(sum_row(L("subtotal"), g["base"], "sum first"))
        rows.append(sum_row(f"{tax_name} ({rate}%)", g["tax"], "sum last"))
    if not multi:
        rows[-1] = rows[-1].replace("class='sum last'", "class='sum last final'")  # no rule before the total
    # With several rates, the overall net amount and tax payable are shown before the total
    # (VAT Directive art. 226: tax payable as one amount).
    def grand_row(label, value):
        return (f'<div><span>{esc(label)}</span>'
                f'<span>{esc(fmt_money(Decimal(value), cur))}</span></div>')
    grand = []
    if multi:
        grand += [grand_row(L("total_excl"), t["net"]), grand_row(L("total_tax"), t["tax_total"])]
    sums = f'<div class="grand">{"".join(grand)}</div>' if grand else ""
    total = (f'<div class="total-band"><div>{esc(L("total_due") if is_inv else L("total"))}</div>'
             f'<div>{esc(fmt_money(Decimal(t["total"]), cur))}</div></div>')

    # Everything below the total is one block of plain notes, paragraph by paragraph: tax
    # clauses, exchange rates, payment instructions, the document's own notes. Free text may
    # use {number} for the document number (e.g. "Reference: {number}").
    def free(text):
        return lines_html(str(text).replace("{number}", doc.get("number") or draft_word))

    paras, seen = [], set()
    for it in doc["items"]:
        c = it.get("tax_clause")
        if c and c not in seen:
            seen.add(c)
            paras.append(lines_html(read_clause(root, c)["text"]))
    for f in doc.get("fx", []):
        if f"{str(f['from']).upper()}->{str(f['to']).upper()}" in t["fx_used"]:
            paras.append(esc(f"{L('exchange_rate')}: 1 {f['from']} = {f['rate']} {f['to']} "
                             f"({f['source']}, {fmt_date(f['date'], cfg)})"))
    if is_inv and payment and not cash:  # paid in cash: no bank details
        keys = ["account_holder", "bank", "iban", "swift", "account_number", "routing"]
        lines = [esc(f"{L(k)}: {payment[k]}") for k in keys if payment.get(k)]
        if payment.get("instructions"):
            lines.append(free(payment["instructions"]))
        if lines:
            paras.append("<br>".join(lines))
    if doc.get("notes"):
        paras.append(free(doc["notes"]))
    notes_html = "".join(f"<p>{p}</p>" for p in paras)
    notes_html = f'<div class="notes">{notes_html}</div>' if notes_html else ""

    repl = {
        "lang": esc(LOCALE["lang"]),
        "l_description": esc(L("description")),
        "l_qty": esc(L("qty")),
        "l_amount": esc(L("amount")),
        "title": esc(f"{title} {doc.get('number') or draft_word}"),
        "watermark": f'<div class="watermark">{esc(draft_word)}</div>' if draft else "",
        "logo": logo_html(root, issuer),
        # header shows the short trading name; the full legal name stays in the footer
        "issuer_name": esc(issuer.get("short_name") or issuer.get("name")),
        "issuer_lines": "<br>".join(issuer_lines(issuer, tax_label)),
        "buyer_lines": "<br>".join(buyer_lines(doc.get("buyer", {}), tax_label)),
        "doc_title": esc(title),
        "number": esc(doc.get("number") or draft_word),
        "meta": "<br>".join(f"{esc(k)}: {esc(v)}" for k, v in meta),
        "rows": "".join(rows),
        "sums": sums,
        "total": total,
        "notes": notes_html,
        # issuer details in small print at the foot of the page, as on utility invoices
        # one line (wraps only if too long): legal name, address, tax ID and contacts
        "footer": "<br>".join(x for x in [
            esc(" · ".join(v for v in [issuer.get("name") or "",
                                       one_line(issuer.get("address") or []),
                                       ids_line(issuer, tax_label)] if v)),
            esc(cfg.get("footer", ""))] if x),
    }
    out = template_path(root).read_text(encoding="utf-8")
    for k, v in repl.items():
        out = out.replace("{{" + k + "}}", v)
    return out


def render_pdf(html_text: str, pdf_path: Path) -> None:
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "doc.html"
        src.write_text(html_text, encoding="utf-8")
        exe = browser_path()
        # the headless shell is headless-only and rejects --headless=new
        shell = "headless_shell" in exe or "headless-shell" in exe
        cmd = [exe, "--headless" if shell else "--headless=new", "--disable-gpu",
               "--no-first-run", f"--user-data-dir={Path(tmp) / 'profile'}", "--no-pdf-header-footer",
               "--print-to-pdf-no-header", f"--print-to-pdf={pdf_path}", src.as_uri()]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            cmd.insert(1, "--no-sandbox")  # sandboxes run as root, where Chromium refuses its own sandbox
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            die(f"PDF rendering timed out with {exe}. Set SAY_INVOICE_BROWSER to a headless "
                "Chromium build (e.g. chrome-headless-shell).")
        if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
            die(f"PDF rendering failed (exit {r.returncode}): {r.stderr.strip()[-800:]}")


# -------------------------------------------------------------------- guided setup

# What the user has to decide, in the order a person would be asked it. `missing` turns the
# ones that are still empty into numbered steps, so Claude can ask one question per message
# instead of listing fields. "scope" is the document the step is needed for; "all" is always.
SETUP_STEPS = [
    {"field": "issuer.short_name", "scope": "all", "required": True,
     "question": "Which short name should appear large at the top of your documents?",
     "hint": "It may be the same as the full business name."},
    {"field": "issuer.name", "scope": "all", "required": True,
     "question": "What is the full legal name of the business, as it has to appear on a document?",
     "hint": "With the legal form and the owner's name where the country requires it."},
    {"field": "issuer.address", "scope": "all", "required": True,
     "question": "What is the business address?",
     "hint": "Street, postcode and city - one line each."},
    {"field": "issuer.tax_id", "scope": "all", "required": False,
     "question": "What is the business tax ID (VAT ID, OIB, EIN ...)?",
     "hint": "Optional - skip it if documents in that country carry none."},
    {"field": "country", "scope": "all", "required": False,
     "question": "Which country is the business invoicing from?",
     "hint": "Two-letter code; it decides which exchange-rate rule applies."},
    {"field": "currency", "scope": "all", "required": True,
     "question": "Which currency are documents issued in by default?",
     "hint": "Three-letter code, e.g. EUR."},
    {"field": "payment", "scope": "invoice", "required": True,
     "question": "How should the buyer pay?",
     "hint": "IBAN and SWIFT, other account details, or free text to print on the invoice."},
    {"field": "defaults.payment_terms_days", "scope": "invoice", "required": False,
     "question": "In how many days is an invoice due?",
     "hint": "14 days is a common default."},
    {"field": "numbering.invoice", "scope": "invoice", "required": False,
     "question": "Which numbering format should invoices use?",
     "hint": "INV-{YYYY}-{NNNN} gives INV-2026-0001."},
    {"field": "defaults.quote_valid_days", "scope": "quote", "required": False,
     "question": "How long does a quote stay valid?",
     "hint": "30 days is a common default."},
    {"field": "numbering.quote", "scope": "quote", "required": False,
     "question": "Which numbering format should quotes use?",
     "hint": "Q-{YYYY}-{NNNN} gives Q-2026-0001."},
]

PAYMENT_KEYS = ["account_holder", "bank", "iban", "swift", "account_number", "routing",
                "instructions"]

SETTABLE = {
    "issuer.short_name": "text", "issuer.name": "text", "issuer.address": "lines",
    "issuer.tax_id": "text", "issuer.email": "text", "issuer.phone": "text",
    "issuer.website": "text", "issuer.logo": "text",
    "tax_id_label": "text", "tax_name": "text", "language": "text", "footer": "text",
    "date_format": "text", "country": "country", "currency": "currency", "git": "git",
    "defaults.payment_terms_days": "days", "defaults.quote_valid_days": "days",
    "numbering.invoice": "pattern", "numbering.quote": "pattern",
}


def cfg_get(cfg: dict, field: str):
    cur = cfg
    for part in field.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def cfg_set(cfg: dict, field: str, value) -> None:
    parts = field.split(".")
    cur = cfg
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = value


def setup_steps(cfg: dict, for_type: str | None = None) -> list[dict]:
    """The settings that are still empty, numbered in the order to ask them."""
    wanted = {"all"} | ({for_type} if for_type else set())
    todo = [s for s in SETUP_STEPS if s["scope"] in wanted and not cfg_get(cfg, s["field"])]
    return [{"n": i, "of": len(todo), "field": s["field"], "required": s["required"],
             "question": s["question"], "hint": s["hint"]} for i, s in enumerate(todo, 1)]


def coerce_setting(field: str, kind: str, values: list[str]):
    """One validated config value. Rejects what the renderer or the numbering could not use."""
    joined = " ".join(values).strip()
    if kind == "lines":
        lines = [ln.strip() for v in values for ln in v.splitlines() if ln.strip()]
        if not lines:
            die(f"{field}: give at least one line")
        return lines
    if not joined:
        die(f"{field}: value is empty")
    if kind == "days":
        if not re.fullmatch(r"\d{1,4}", joined):
            die(f"{field}: give a whole number of days, not '{joined}'")
        return int(joined)
    if kind == "currency":
        if not re.fullmatch(r"[A-Za-z]{3}", joined):
            die(f"{field}: give a three-letter currency code, not '{joined}'")
        return joined.upper()
    if kind == "country":
        if not re.fullmatch(r"[A-Za-z]{2}", joined):
            die(f"{field}: give the two-letter country code, not '{joined}'")
        return joined.upper()
    if kind == "git":
        if joined not in ("ask", "never"):
            die(f"{field}: use 'ask' or 'never', not '{joined}'")
        return joined
    if kind == "pattern":
        number_regex(joined)  # raises if the pattern has no {N...} counter
        return joined
    return joined


# ------------------------------------------------------------------------ commands

PH_OPEN, PH_CLOSE = "\x01", "\x02"  # placeholder markers, turned into highlighted spans


def fill_placeholders(doc: dict, cfg: dict, show: bool) -> list[str]:
    """For a preview: list the seller/buyer/payment data still missing (ask the user). With
    show=True (a sample, "show me what it will look like") a highlighted placeholder marks
    where each piece goes; otherwise those places simply stay empty."""
    set_locale(cfg)
    ph = lambda key: PH_OPEN + L("ph_" + key) + PH_CLOSE
    doc["seller"] = json.loads(json.dumps(doc["seller"]))
    issuer, missing = doc["seller"]["issuer"], []
    for k in ("short_name", "name", "address", "tax_id"):
        if not issuer.get(k):
            missing.append(f"issuer.{k}")
            if show:
                issuer[k] = [ph(k)] if k == "address" else ph(k)
    buyer = doc.setdefault("buyer", {})
    if not buyer.get("retail"):
        if not buyer.get("name"):
            missing.append("buyer.name")
            if show:
                buyer["name"] = ph("buyer_name")
        # the address is optional: only a sample marks where it would go
        if show and not buyer.get("address"):
            buyer["address"] = [ph("buyer_address")]
    if (doc["type"] == "invoice" and doc.get("payment_method") != "cash"
            and not doc["seller"]["payment"]):
        missing.append("payment")
        if show:
            doc["seller"]["payment"] = {"instructions": ph("payment")}
    return missing


def show_placeholders(html_text: str) -> str:
    return html_text.replace(PH_OPEN, '<span class="ph">[').replace(PH_CLOSE, "]</span>")


def prepared(args, root: Path, cfg: dict) -> dict:
    doc = fill_defaults(load_json(Path(args.draft)), cfg, dt.date.today())
    problems = validate(doc, root)
    if problems:
        emit({"ok": False, "problems": problems})
        sys.exit(2)
    return doc


def cmd_setup(args) -> None:
    """Scaffold a workspace in the given folder; never overwrites anything."""
    root = Path(args.root or os.getcwd()).resolve()
    existing = next((p for p in [root, *root.parents] if (p / CONFIG_NAME).is_file()), None)
    if existing and existing != root:
        die(f"{existing} is already a say-invoice workspace (this folder is inside it)")
    created = []
    cfg = root / CONFIG_NAME
    if not cfg.exists():
        write_json(cfg, {"issuer": {"name": "", "address": []}, "currency": "", "payment": {}})
        created.append(CONFIG_NAME)
    for d in ("clauses", "drafts"):
        (root / d).mkdir(exist_ok=True)
        if d != "drafts" and not any((root / d).iterdir()):
            (root / d / ".gitkeep").touch()
            created.append(f"{d}/")
    if not (root / TEMPLATE_REL).is_file():
        copy_template(root)
        created.append(TEMPLATE_REL)
    gi = root / ".gitignore"
    lines = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    if "drafts/" not in lines:
        gi.write_text("\n".join(lines + ["drafts/"]) + "\n", encoding="utf-8")
        created.append(".gitignore (drafts/)")
    emit({"ok": True, "root": str(root), "created": created})


def cmd_labels(args) -> None:
    """Every label key with its English text, for translating the documents into a language
    that is not built in. Save the translations as "labels" in the config."""
    root = find_root(Path(args.root or os.getcwd()))
    cfg = load_config(root)
    lang = str(cfg.get("language") or "en").lower()
    emit({"ok": True, "language": lang, "built_in": sorted(LABELS),
          "english": LABELS["en"], **label_gaps(cfg)})


def cmd_status(args) -> None:
    root = find_root(Path(args.root or os.getcwd()))
    cfg = load_config(root)
    issuer, pay = cfg.get("issuer", {}), cfg.get("payment", {})
    missing = [k for k, ok in [
        ("issuer.name", issuer.get("name")), ("issuer.short_name", issuer.get("short_name")),
        ("issuer.address", issuer.get("address")),
        ("currency", cfg.get("currency")), ("payment (needed for invoices)", pay)] if not ok]
    try:
        browser = browser_path()
    except UserError as e:
        browser = f"MISSING: {e}"
    emit({
        "root": str(root),
        "missing_required": missing,
        "not_yet_decided": [k for k in ("numbering", "defaults", "git") if not cfg.get(k)],
        "clauses": sorted(p.stem for p in (root / "clauses").glob("*.md")) if (root / "clauses").is_dir() else [],
        "issued": {t: len(issued_docs(root, t)) for t in FOLDERS},
        "language": str(cfg.get("language") or "en").lower(),
        "labels_untranslated": len(label_gaps(cfg)["untranslated"]),
        "browser": browser,
        "template": template_state(root),
    })


def cmd_missing(args) -> None:
    """What the user still has to decide, as numbered steps. Ask one step per message and save
    each answer with 'config set' before asking the next; the numbering comes from this call."""
    root = find_root(Path(args.root or os.getcwd()))
    steps = setup_steps(load_config(root), args.for_type)
    emit({"ok": True, "for": args.for_type or "any document",
          "complete": not steps, "steps": steps})


def cmd_config(args) -> None:
    """Set one config value, validated, without rewriting the rest of say-invoice.json."""
    root = find_root(Path(args.root or os.getcwd()))
    cfg = load_config(root)
    field = args.field
    if field.startswith("payment."):
        key = field.split(".", 1)[1]
        if key not in PAYMENT_KEYS:
            die(f"Unknown payment field '{key}'. Use one of: {', '.join(PAYMENT_KEYS)}")
        kind = "text"
    elif field in SETTABLE:
        kind = SETTABLE[field]
    else:
        die(f"'{field}' cannot be set this way. Settable: {', '.join(sorted(SETTABLE))}, "
            f"payment.<{'|'.join(PAYMENT_KEYS)}>. Edit say-invoice.json for anything else.")
    value = coerce_setting(field, kind, args.value)
    cfg_set(cfg, field, value)
    write_json(root / CONFIG_NAME, cfg)
    emit({"ok": True, "field": field, "value": value,
          "still_missing": [s["field"] for s in setup_steps(cfg, args.for_type)]})


def cmd_template(args) -> None:
    """Which template the workspace renders with; --copy puts an editable copy in it. The copy
    belongs to the user: plugin updates never touch it."""
    root = find_root(Path(args.root or os.getcwd()))
    if not args.copy:
        emit({"ok": True, **template_state(root)})
        return
    own, backup = root / TEMPLATE_REL, None
    if own.is_file():
        if not args.force:
            die(f"{TEMPLATE_REL} already exists - edit it. To start over from the template the "
                "plugin ships, pass --force (your copy is kept as .bak).")
        backup = own.parent / (own.name + ".bak")
        shutil.copyfile(own, backup)
    copy_template(root)
    emit({"ok": True, "copied": TEMPLATE_REL, "from": str(TEMPLATE),
          "backup": str(backup) if backup else None, **template_state(root)})


def cmd_next_number(args) -> None:
    root = find_root(Path(args.root or os.getcwd()))
    d = parse_date(args.date, "--date") if args.date else dt.date.today()
    emit({"type": args.type, "next": next_number(root, load_config(root), args.type, d)})


def cmd_totals(args) -> None:
    root = find_root(Path(args.root or os.getcwd()))
    doc = prepared(args, root, load_config(root))
    emit({"ok": True, "totals": compute(doc)})


def cmd_preview(args) -> None:
    """Draft PDF, nothing issued or numbered. Missing seller/buyer/payment data is listed in
    "missing" and left empty, or shown as highlighted placeholders with --placeholders (a
    sample of where everything goes). Only items and tax must be complete."""
    root = find_root(Path(args.root or os.getcwd()))
    cfg = load_config(root)
    doc = fill_defaults(load_json(Path(args.draft)), cfg, dt.date.today())
    missing = fill_placeholders(doc, cfg, show=args.placeholders)
    problems = validate(doc, root, draft=True)
    if problems:
        emit({"ok": False, "problems": problems, "missing": missing})
        sys.exit(2)
    out = root / "drafts" / (Path(args.draft).stem + ".pdf")
    render_pdf(show_placeholders(build_html(doc, root, cfg, draft=True)), out)
    emit({"ok": True, "pdf": str(out), "missing": missing, "totals": compute(doc)})


def cmd_issue(args) -> None:
    root = find_root(Path(args.root or os.getcwd()))
    cfg = load_config(root)
    doc = prepared(args, root, cfg)
    if doc.get("number"):
        die("The draft already has a number; numbers are assigned only by 'issue'")
    issue = parse_date(doc["issue_date"], "issue_date")
    today = dt.date.today()
    if issue != today and not args.allow_date:
        die(f"issue_date {issue} is not today ({today}). Pass --allow-date if the user "
            "explicitly wants that date.")
    doc.pop("_fx_rule", None)
    doc["fx_rule"] = cfg.get("fx_rule") if doc.get("fx") else None
    if doc["fx_rule"] is None:
        doc.pop("fx_rule")
    doc["number"] = next_number(root, cfg, doc["type"], issue)
    doc["issued_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    doc["totals"] = compute(doc)
    doc["status"] = "issued"
    folder = year_folder(root, doc["type"], issue.year)
    jpath, ppath = folder / f"{doc['number']}.json", folder / f"{doc['number']}.pdf"
    if jpath.exists() or ppath.exists():
        die(f"{jpath} already exists; refusing to overwrite an issued document")
    render_pdf(build_html(doc, root, cfg, draft=False), ppath)
    write_json(jpath, doc)
    if not args.keep_draft:
        Path(args.draft).unlink(missing_ok=True)
        (root / "drafts" / (Path(args.draft).stem + ".pdf")).unlink(missing_ok=True)
    emit({"ok": True, "number": doc["number"], "json": str(jpath.relative_to(root)),
          "pdf": str(ppath.relative_to(root)), "total": fmt_money(Decimal(doc["totals"]["total"]), doc["currency"])})


def find_issued(root: Path, number: str) -> tuple[dict, Path]:
    for t in FOLDERS:
        for folder in type_folders(root, t):
            p = folder / f"{number}.json"
            if p.is_file():
                return load_json(p), p
    die(f"No issued document numbered {number}")


def cmd_from_quote(args) -> None:
    root = find_root(Path(args.root or os.getcwd()))
    q, _ = find_issued(root, args.number)
    if q.get("type") != "quote":
        die(f"{args.number} is not a quote")
    draft = {"type": "invoice", "reference": f"Quote {q['number']}", "currency": q["currency"],
             "buyer": q["buyer"], "items": q["items"]}
    for k in ("fx", "notes", "supply_date"):
        if q.get(k):
            draft[k] = q[k]
    out = root / "drafts" / f"invoice-from-{q['number']}.json"
    if out.exists():
        die(f"{out.relative_to(root)} already exists")
    write_json(out, draft)
    emit({"ok": True, "draft": str(out.relative_to(root)),
          "check": "Confirm with the user: fx rates and dates may need refreshing for the invoice."})


def cmd_render(args) -> None:
    root = find_root(Path(args.root or os.getcwd()))
    cfg = load_config(root)
    doc, jpath = find_issued(root, args.number)
    out = jpath.with_suffix(".pdf")
    tmp = out.with_suffix(".rerender.pdf")
    render_pdf(build_html(doc, root, cfg, draft=False), tmp)
    tmp.replace(out)
    emit({"ok": True, "pdf": str(out.relative_to(root))})


def cmd_list(args) -> None:
    root = find_root(Path(args.root or os.getcwd()))
    rows = []
    for t in FOLDERS:
        if args.type and args.type != t:
            continue
        for d in issued_docs(root, t):
            rows.append({"type": t, "number": d.get("number"), "issue_date": d.get("issue_date"),
                         "buyer": (d.get("buyer") or {}).get("name"),
                         "total": d.get("totals", {}).get("total"), "currency": d.get("currency"),
                         "path": d["_path"]})
    emit(rows)


def cmd_items(args) -> None:
    """Items used before, derived from issued invoices and quotes (newest first): description,
    unit, price, currency, tax rate and clause, last buyer and date. No separate catalog to
    keep in sync; the issued documents are the record (and travel with the chat-mode register)."""
    root = find_root(Path(args.root or os.getcwd()))
    q = (args.buyer or "").lower()
    found = {}
    docs = [d for t in FOLDERS for d in issued_docs(root, t)]
    docs.sort(key=lambda d: (d.get("issue_date", ""), d.get("number", "")), reverse=True)
    for d in docs:
        buyer = (d.get("buyer") or {}).get("name", "")
        if q and q not in buyer.lower():
            continue
        cur = d.get("currency")
        for it in d.get("items", []):
            icur = str(it.get("currency") or cur or "").upper()
            key = (str(it.get("description", "")).strip().lower(), icur)
            if key in found:
                found[key]["times_used"] += 1
                continue
            found[key] = {"description": it.get("description"), "unit": it.get("unit", ""),
                          "unit_price": str(it.get("unit_price")), "currency": icur,
                          "last_quantity": str(it.get("quantity")),
                          "tax_rate": str(it.get("tax_rate")), "tax_clause": it.get("tax_clause"),
                          "last_buyer": buyer, "last_used": d.get("issue_date"),
                          "last_document": d.get("number"), "times_used": 1}
    emit(list(found.values()))


BUNDLE_SCHEMA = "say-invoice/1"


def cmd_export(args) -> None:
    """Everything that must survive the session, as one JSON bundle: config, clauses, issued
    documents and the workspace's own template (drafts and PDFs excluded: drafts are scratch,
    PDFs are re-rendered from the frozen JSON with 'render')."""
    root = find_root(Path(args.root or os.getcwd()))
    cdir = root / "clauses"
    bundle = {
        "schema": BUNDLE_SCHEMA,
        "exported_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "config": load_config(root),
        "clauses": {p.stem: p.read_text(encoding="utf-8") for p in sorted(cdir.glob("*.md"))} if cdir.is_dir() else {},
    }
    if (root / TEMPLATE_REL).is_file():
        bundle["template"] = (root / TEMPLATE_REL).read_text(encoding="utf-8")
    for t, folder in FOLDERS.items():
        bundle[folder] = {d["number"]: {k: v for k, v in d.items() if k != "_path"}
                          for d in issued_docs(root, t) if d.get("number")}
    if args.out:
        write_json(Path(args.out), bundle)
        emit({"ok": True, "out": args.out, "issued": {f: len(bundle[f]) for f in FOLDERS.values()}})
    else:
        emit(bundle)


def cmd_import(args) -> None:
    """Load a bundle into the workspace. The bundle is authoritative for config, clauses and the
    template; issued documents are added, and an existing one that differs is refused, never
    overwritten."""
    bundle = load_json(Path(args.bundle))
    if bundle.get("schema") != BUNDLE_SCHEMA:
        die(f"Not a say-invoice bundle (schema '{bundle.get('schema')}', expected '{BUNDLE_SCHEMA}')")
    root = Path(args.root or os.getcwd()).resolve()
    if not (root / CONFIG_NAME).is_file():
        cmd_setup_quiet(root)
    if not isinstance(bundle.get("config"), dict):
        die("Bundle has no config object")
    write_json(root / CONFIG_NAME, bundle["config"])
    if isinstance(bundle.get("template"), str) and bundle["template"].strip():
        write_template(root, bundle["template"], "bundle")
    for cid, text in (bundle.get("clauses") or {}).items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", cid):
            die(f"Bad clause id in bundle: '{cid}'")
        (root / "clauses").mkdir(exist_ok=True)
        (root / "clauses" / f"{cid}.md").write_text(text, encoding="utf-8")
    added, same = [], 0
    for t, folder in FOLDERS.items():
        for number, doc in (bundle.get(folder) or {}).items():
            if doc.get("number") != number or doc.get("type") != t:
                die(f"Bundle entry {folder}/{number} does not match its own number/type")
            year = str(doc.get("issue_date", ""))[:4]
            if not re.fullmatch(r"\d{4}", year):
                die(f"{number}: issue_date missing or malformed")
            jpath = year_folder(root, t, int(year)) / f"{number}.json"
            if jpath.exists():
                if load_json(jpath) != doc:
                    die(f"{jpath.relative_to(root)} exists and differs from the bundle; refusing to overwrite")
                same += 1
                continue
            write_json(jpath, doc)
            added.append(number)
    emit({"ok": True, "root": str(root), "added": added, "unchanged": same,
          "clauses": sorted((bundle.get("clauses") or {}).keys()),
          "template": template_state(root),
          "note": "PDFs are not in the bundle; run 'render <number>' when one is needed."})


def cmd_setup_quiet(root: Path) -> None:
    write_json(root / CONFIG_NAME, {"issuer": {"name": "", "address": []}, "currency": "", "payment": {}})
    for d in ("clauses", "drafts"):
        (root / d).mkdir(exist_ok=True)


def main() -> None:
    ap = argparse.ArgumentParser(prog="sayinv", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", help="workspace folder (default: search upward from cwd)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("setup").set_defaults(fn=cmd_setup)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("labels").set_defaults(fn=cmd_labels)
    p = sub.add_parser("missing")
    p.add_argument("--for", dest="for_type", choices=["invoice", "quote"],
                   help="also include what that document type needs")
    p.set_defaults(fn=cmd_missing)
    p = sub.add_parser("config")
    cs = p.add_subparsers(dest="config_cmd", required=True)
    s = cs.add_parser("set")
    s.add_argument("field", help="e.g. issuer.short_name, currency, payment.iban")
    s.add_argument("value", nargs="+", help="the value; several arguments become several lines")
    s.add_argument("--for", dest="for_type", choices=["invoice", "quote"],
                   help="which document type the remaining steps are for")
    s.set_defaults(fn=cmd_config)
    p = sub.add_parser("template")
    p.add_argument("--copy", action="store_true",
                   help="put an editable copy of the plugin's template in the workspace")
    p.add_argument("--force", action="store_true",
                   help="with --copy: replace an existing copy (kept as document.html.bak)")
    p.set_defaults(fn=cmd_template)
    p = sub.add_parser("next-number")
    p.add_argument("type", choices=list(FOLDERS))
    p.add_argument("--date")
    p.set_defaults(fn=cmd_next_number)
    p = sub.add_parser("fx")
    p.add_argument("base")
    p.add_argument("to")
    p.add_argument("--date", help="YYYY-MM-DD; default: latest (ECB: last 90 days only)")
    p.add_argument("--source", default="ecb", help="rate provider: ecb (default) or hnb")
    p.set_defaults(fn=cmd_fx)
    for name, fn in (("totals", cmd_totals), ("preview", cmd_preview)):
        p = sub.add_parser(name)
        p.add_argument("draft")
        if name == "preview":
            p.add_argument("--placeholders", action="store_true",
                           help="mark missing seller/buyer/payment data with placeholders (a sample)")
        p.set_defaults(fn=fn)
    p = sub.add_parser("issue")
    p.add_argument("draft")
    p.add_argument("--allow-date", action="store_true", help="accept an issue_date other than today")
    p.add_argument("--keep-draft", action="store_true")
    p.set_defaults(fn=cmd_issue)
    p = sub.add_parser("from-quote")
    p.add_argument("number")
    p.set_defaults(fn=cmd_from_quote)
    p = sub.add_parser("render")
    p.add_argument("number")
    p.set_defaults(fn=cmd_render)
    p = sub.add_parser("list")
    p.add_argument("--type", choices=list(FOLDERS))
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("items")
    p.add_argument("--buyer", help="only items billed to buyers whose name contains this")
    p.set_defaults(fn=cmd_items)
    p = sub.add_parser("export")
    p.add_argument("--out", help="write the bundle to this file instead of stdout")
    p.set_defaults(fn=cmd_export)
    p = sub.add_parser("import")
    p.add_argument("bundle")
    p.set_defaults(fn=cmd_import)

    args = ap.parse_args()
    try:
        args.fn(args)
    except UserError as e:
        emit({"ok": False, "error": str(e)})
        sys.exit(2)


if __name__ == "__main__":
    main()
