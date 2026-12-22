#!/usr/bin/env python3
"""say-invoice engine: numbering, totals, validation and PDF rendering.

The conversation (Claude) decides *what* goes on a document; this script makes the
mechanical parts deterministic: the next number, the arithmetic, the checks and
the PDF. Standard library only.

The engine keeps no state. The user's record is the register artifact (see
references/register.md); for each operation Claude reads what it needs from the register,
writes it to a job file, runs one command and writes the result back. A job file holds:

    {
      "config":    {...},                       # meta/config.config
      "counters":  {"invoice": {"2026": 3}},    # meta/config.counters (for issue/next-number)
      "clauses":   {"<id>": "<md text>"},       # only the clauses the items use
      "template":  {"html": "...", ...},        # meta/template, if the user has their own
      "logo":      "data:image/png;base64,...", # meta/logo, if set
      "draft":     {...},                       # totals / preview / issue
      "document":  {...},                       # render / from-quote: an issued document
      "documents": [{...}, ...],                # items: earlier issued documents
      "numbers":   ["INV-2026-0001", ...]       # only to seed counters in an older register
    }

Every command prints JSON; nothing is written except the PDF named by --out.

Commands (run `sayinv.py <command> -h` for options):

    status        what is configured, what is missing, browser and template state
    missing       what is still missing, as numbered steps for a step-by-step setup
    labels        every document label (English text) and which ones the language still lacks
    config set    validate one config value and print the updated config
    template      the template in use and its drift; --print-plugin prints the shipped one
    next-number   the number the next invoice/quote would get
    fx            exchange rate from a built-in provider (ECB, HNB)
    totals        compute totals of a draft
    preview       render a draft PDF with a DRAFT watermark
    issue         assign the number, freeze the data, render the PDF
    from-quote    an invoice draft from an issued quote
    render        re-render the PDF of an issued document
    items         items used before, from earlier documents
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

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = PLUGIN_ROOT / "templates" / "document.html"   # shipped with the plugin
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


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        die(f"File not found: {path}")
    except json.JSONDecodeError as e:
        die(f"{path} is not valid JSON: {e}")


def load_job(path: str) -> dict:
    """The job file Claude wrote for this command. A config that is still wrapped as the
    register stores it ({schema, config, ...}) is unwrapped."""
    job = load_json(Path(path))
    if not isinstance(job, dict):
        die("The job file must hold a JSON object")
    cfg = job.get("config")
    if isinstance(cfg, dict) and isinstance(cfg.get("config"), dict) and "schema" in cfg:
        job.setdefault("counters", cfg.get("counters") or {})
        cfg = cfg["config"]
    if not isinstance(cfg, dict):
        die("The job has no 'config' object (meta/config.config from the register)")
    job["config"] = cfg
    return job


def job_part(job: dict, key: str, what: str) -> dict:
    v = job.get(key)
    if not isinstance(v, dict):
        die(f"The job has no '{key}' object ({what})")
    return v


# ------------------------------------------------------------------------- clauses

def read_clause(clauses: dict, clause_id: str) -> dict:
    """A clause's markdown: optional '---' frontmatter (key: value), then the printed text."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", clause_id or ""):
        die(f"tax_clause '{clause_id}' must be a lowercase slug like 'eu-reverse-charge'")
    raw = clauses.get(clause_id)
    if isinstance(raw, dict):
        raw = raw.get("md")
    if not isinstance(raw, str):
        die(f"tax_clause '{clause_id}' is not in the job. Read clauses/{clause_id} from the "
            "register, or create it (with its legal basis) before using it.")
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
        die(f"clause '{clause_id}' has no text to print on the document")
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


def counter_key(pattern: str, year: int) -> str:
    """Counters are kept per year when the pattern restarts every year, else under "all"."""
    return str(year) if number_regex(pattern)[1] else "all"


def seed_from_numbers(pattern: str, numbers: list, doc_type: str) -> dict:
    """Counters for a register that predates them, from the numbers already issued."""
    rx, per_year = number_regex(pattern)
    out: dict = {}
    for n in numbers or []:
        m = rx.match(str(n))
        if not m:
            continue
        if per_year:
            y = m.groupdict().get("y4") or (m.groupdict().get("y2") and "20" + m.group("y2"))
            key = str(y)
        else:
            key = "all"
        out[key] = max(out.get(key, 0), int(m.group("seq")))
    return out


def next_number(job: dict, doc_type: str, issue_date: dt.date) -> tuple[str, dict]:
    """The next number and the counters to write back with it (in the same atomic write)."""
    cfg = job["config"]
    pattern = cfg.get("numbering", {}).get(doc_type) or DEFAULT_NUMBERING[doc_type]
    counters = json.loads(json.dumps(job.get("counters") or {}))
    mine = counters.get(doc_type)
    if mine is None:
        if "numbers" not in job:
            die(f"The register has no '{doc_type}' counter yet. If it already holds issued "
                f"{FOLDERS[doc_type]}, put their numbers in the job as \"numbers\" (once, to "
                "seed the counter); for a new register pass \"numbers\": [].")
        mine = seed_from_numbers(pattern, job.get("numbers"), doc_type)
    key = counter_key(pattern, issue_date.year)
    seq = int(mine.get(key, 0)) + 1
    mine[key] = seq
    counters[doc_type] = mine
    return format_number(pattern, seq, issue_date.year), counters


# ---------------------------------------------------------------------------- fx

ECB_DAILY = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
ECB_90D = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"


def fetch(url: str) -> bytes:
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.read()
    except Exception as e:
        die(f"Could not fetch {url}: {e}")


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


def validate(doc: dict, job: dict, draft: bool = False) -> list[dict]:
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
            read_clause(job.get("clauses") or {}, c)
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


def logo_html(job: dict, issuer: dict) -> str:
    """The logo from the job ("logo": a data: URI, from meta/logo in the register). An
    issuer.logo that is itself a data: URI works too."""
    if not issuer.get("logo"):
        return ""  # no logo on this document (an issued one keeps what it had at issue time)
    logo = job.get("logo")
    if isinstance(logo, dict):
        logo = logo.get("data_uri")
    if not logo and str(issuer.get("logo") or "").startswith("data:"):
        logo = issuer["logo"]
    if not logo:
        die("The document has a logo but the job does not: read meta/logo from the register "
            "and put its data_uri in the job as \"logo\"")
    if not re.fullmatch(r"data:image/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+", logo):
        die("logo must be a data:image/...;base64,... URI")
    return f'<img class="logo" src="{esc(logo)}" alt="">'


def logo_data_uri(path: str) -> str:
    """A logo file the user gave, as the data: URI the register keeps."""
    p = Path(path)
    if not p.is_file():
        die(f"Logo file not found: {path}")
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    if not mime.startswith("image/"):
        die(f"{path} is not an image")
    return f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode()}"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plugin_template() -> str:
    return TEMPLATE.read_text(encoding="utf-8")


def plugin_version() -> str:
    try:
        manifest = PLUGIN_ROOT.parent.parent / ".claude-plugin" / "plugin.json"
        return json.loads(manifest.read_text(encoding="utf-8")).get("version", "")
    except (OSError, json.JSONDecodeError):
        return ""


def own_template(job: dict) -> dict | None:
    """The user's own template from the job (meta/template), or None for the plugin's. A
    string is taken as the HTML itself."""
    t = job.get("template")
    if not t:
        return None
    if isinstance(t, str):
        t = {"html": t}
    if not isinstance(t, dict) or not isinstance(t.get("html"), str) or not t["html"].strip():
        die("job 'template' must be meta/template from the register, with its 'html'")
    if t.get("sha256") and sha256_text(t["html"]) != t["sha256"]:
        die("The register's template does not match its sha256: the entry is broken. Render "
            "with the plugin's template (leave 'template' out of the job) and tell the user.")
    return t


def template_text(job: dict) -> str:
    t = own_template(job)
    return t["html"] if t else plugin_template()


def placeholders_in(text: str) -> set:
    return set(re.findall(r"\{\{(\w+)\}\}", text))


def template_state(job: dict) -> dict:
    """Which template renders the documents and whether the plugin has since shipped a
    different one than the user's copy was made from. Nothing is ever overwritten here."""
    shipped = plugin_template()
    t = own_template(job)
    if not t:
        return {"in_use": "plugin", "plugin_template_sha256": sha256_text(shipped),
                "plugin_version": plugin_version()}
    state = {"in_use": "register", "sha256": sha256_text(t["html"]),
             "from_plugin_version": t.get("plugin_version", ""),
             "plugin_ships_a_newer_template":
                 bool(t.get("plugin_template_sha256"))
                 and t["plugin_template_sha256"] != sha256_text(shipped)}
    missing = placeholders_in(shipped) - placeholders_in(t["html"])
    if missing:
        state["missing_placeholders"] = sorted(missing)
        state["warning"] = ("the user's template has no place for data the plugin now renders; "
                            "add these placeholders to it, or start over from the shipped one")
    return state


def build_html(doc: dict, job: dict, cfg: dict, draft: bool) -> str:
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
            paras.append(lines_html(read_clause(job.get("clauses") or {}, c)["text"]))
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
        "logo": logo_html(job, issuer),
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
    out = template_text(job)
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
    "issuer.website": "text",
    "tax_id_label": "text", "tax_name": "text", "language": "text", "footer": "text",
    "date_format": "text", "country": "country", "currency": "currency",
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


def pdf_out(args, default_name: str) -> Path:
    """Where the PDF goes: --out, else a fresh temporary folder (the caller uploads it to the
    register and may delete it; nothing here is kept)."""
    if args.out:
        return Path(args.out).resolve()
    return Path(tempfile.mkdtemp(prefix="say-invoice-")) / default_name


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(text)).strip("-") or "draft"


def prepared(job: dict) -> dict:
    doc = fill_defaults(job_part(job, "draft", "the draft from the conversation"),
                        job["config"], dt.date.today())
    problems = validate(doc, job)
    if problems:
        emit({"ok": False, "problems": problems})
        sys.exit(2)
    return doc


def cmd_labels(args) -> None:
    """Every label key with its English text, for translating the documents into a language
    that is not built in. Save the translations as "labels" in the config."""
    cfg = load_job(args.job)["config"]
    lang = str(cfg.get("language") or "en").lower()
    emit({"ok": True, "language": lang, "built_in": sorted(LABELS),
          "english": LABELS["en"], **label_gaps(cfg)})


def cmd_status(args) -> None:
    job = load_job(args.job)
    cfg = job["config"]
    try:
        browser = browser_path()
    except UserError as e:
        browser = f"MISSING: {e}"
    emit({
        "ok": True,
        "missing": [s["field"] for s in setup_steps(cfg, "invoice")],
        "not_yet_decided": [k for k in ("numbering", "defaults") if not cfg.get(k)],
        "counters": job.get("counters") or {},
        "language": str(cfg.get("language") or "en").lower(),
        "labels_untranslated": len(label_gaps(cfg)["untranslated"]),
        "browser": browser,
        "template": template_state(job),
        "plugin_version": plugin_version(),
    })


def cmd_missing(args) -> None:
    """What the user still has to decide, as numbered steps. Ask one step per message and save
    each answer with 'config set' before asking the next; the numbering comes from this call."""
    steps = setup_steps(load_job(args.job)["config"], args.for_type)
    emit({"ok": True, "for": args.for_type or "any document",
          "complete": not steps, "steps": steps})


def cmd_config(args) -> None:
    """Validate one config value and print the whole updated config, to be written back to
    meta/config. Nothing is saved here."""
    cfg = load_job(args.job)["config"]
    field = args.field
    if field == "issuer.logo":
        die("A logo is not a config value: run 'logo <file>' and keep its data_uri in meta/logo")
    if field.startswith("payment."):
        key = field.split(".", 1)[1]
        if key not in PAYMENT_KEYS:
            die(f"Unknown payment field '{key}'. Use one of: {', '.join(PAYMENT_KEYS)}")
        kind = "text"
    elif field in SETTABLE:
        kind = SETTABLE[field]
    else:
        die(f"'{field}' cannot be set this way. Settable: {', '.join(sorted(SETTABLE))}, "
            f"payment.<{'|'.join(PAYMENT_KEYS)}>. Edit the config object for anything else.")
    value = coerce_setting(field, kind, args.value)
    cfg_set(cfg, field, value)
    emit({"ok": True, "field": field, "value": value, "config": cfg,
          "still_missing": [s["field"] for s in setup_steps(cfg, args.for_type)],
          "write_back": "update meta/config with this config and rev + 1 (compare-and-set)"})


def cmd_logo(args) -> None:
    """A logo file as the data: URI the register keeps in meta/logo."""
    uri = logo_data_uri(args.file)
    emit({"ok": True, "data_uri": uri, "bytes": len(uri),
          "write_back": "set meta/logo to {data_uri}, and issuer.logo to \"meta/logo\" in the config"})


def cmd_template(args) -> None:
    """The template in use; --print-plugin writes the shipped template to a file to start an
    edit from. The user's copy lives in the register; plugin updates never touch it."""
    if args.print_plugin:
        out = Path(args.print_plugin)
        out.write_text(plugin_template(), encoding="utf-8")
        emit({"ok": True, "written": str(out), "plugin_template_sha256": sha256_text(plugin_template()),
              "plugin_version": plugin_version()})
        return
    if args.stamp:
        html_text = Path(args.stamp).read_text(encoding="utf-8")
        missing = placeholders_in(plugin_template()) - placeholders_in(html_text)
        emit({"ok": True, "meta_template": {
            "sha256": sha256_text(html_text), "updated": dt.date.today().isoformat(),
            "plugin_version": plugin_version(),
            "plugin_template_sha256": sha256_text(plugin_template())},
            "missing_placeholders": sorted(missing),
            "write_back": "set meta/template to meta_template plus html (the file text)"})
        return
    emit({"ok": True, **template_state(load_job(args.job))})


def cmd_next_number(args) -> None:
    d = parse_date(args.date, "--date") if args.date else dt.date.today()
    number, _ = next_number(load_job(args.job), args.type, d)
    emit({"type": args.type, "next": number})


def cmd_totals(args) -> None:
    emit({"ok": True, "totals": compute(prepared(load_job(args.job)))})


def cmd_preview(args) -> None:
    """Draft PDF, nothing issued or numbered. Missing seller/buyer/payment data is listed in
    "missing" and left empty, or shown as highlighted placeholders with --placeholders (a
    sample of where everything goes). Only items and tax must be complete."""
    job = load_job(args.job)
    cfg = job["config"]
    doc = fill_defaults(job_part(job, "draft", "the draft"), cfg, dt.date.today())
    missing = fill_placeholders(doc, cfg, show=args.placeholders)
    problems = validate(doc, job, draft=True)
    if problems:
        emit({"ok": False, "problems": problems, "missing": missing})
        sys.exit(2)
    out = pdf_out(args, "draft.pdf")
    render_pdf(show_placeholders(build_html(doc, job, cfg, draft=True)), out)
    emit({"ok": True, "pdf": str(out), "missing": missing, "totals": compute(doc)})


def cmd_issue(args) -> None:
    """Number and freeze a draft and render its PDF. Prints the issued document, the counters
    and the row to write back - all in one atomic, compare-and-set write. Until that write
    succeeds the number is not real."""
    job = load_job(args.job)
    cfg = job["config"]
    doc = prepared(job)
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
    doc["number"], counters = next_number(job, doc["type"], issue)
    doc["issued_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    doc["totals"] = compute(doc)
    doc["status"] = "issued"
    out = pdf_out(args, f"{slug(doc['number'])}.pdf")
    render_pdf(build_html(doc, job, cfg, draft=False), out)
    folder = FOLDERS[doc["type"]]
    emit({"ok": True, "number": doc["number"], "pdf": str(out),
          "total": fmt_money(Decimal(doc["totals"]["total"]), doc["currency"]),
          "counters": counters,
          "row_path": f"{folder}/{doc['number']}",
          "row": {"number": doc["number"], "issue_date": doc["issue_date"],
                  "buyer": None if is_retail(doc) else (doc.get("buyer") or {}).get("name"),
                  "total": doc["totals"]["total"], "currency": doc["currency"], "data": doc},
          "write_back": "one atomic write: update meta/config {counters, rev + 1} with the "
                        "version you read, and set the row (new document, no version)"})


def cmd_from_quote(args) -> None:
    q = job_part(load_job(args.job), "document", "the issued quote (quotes/<number>.data)")
    if q.get("type") != "quote":
        die(f"{q.get('number')} is not a quote")
    draft = {"type": "invoice", "reference": f"Quote {q['number']}", "currency": q["currency"],
             "buyer": q["buyer"], "items": q["items"]}
    for k in ("fx", "notes", "supply_date"):
        if q.get(k):
            draft[k] = q[k]
    emit({"ok": True, "draft": draft, "slug": f"invoice-from-{slug(q['number'])}",
          "check": "Confirm with the user: fx rates and dates may need refreshing for the invoice."})


def cmd_render(args) -> None:
    """Re-render an issued document from its frozen data, with the current template."""
    job = load_job(args.job)
    doc = job_part(job, "document", "the issued document (invoices/<number>.data)")
    if doc.get("status") != "issued" or not doc.get("number"):
        die("'document' is not an issued document")
    out = pdf_out(args, f"{slug(doc['number'])}.pdf")
    render_pdf(build_html(doc, job, job["config"], draft=False), out)
    emit({"ok": True, "number": doc["number"], "pdf": str(out)})


def cmd_items(args) -> None:
    """Items used before, from the issued documents in the job (newest first): description,
    unit, price, currency, tax rate and clause, last buyer and date. No separate catalog to
    keep in sync; the issued documents in the register are the record."""
    job = load_job(args.job)
    docs = [d.get("data", d) if isinstance(d, dict) else {} for d in (job.get("documents") or [])]
    q = (args.buyer or "").lower()
    found = {}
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


def main() -> None:
    ap = argparse.ArgumentParser(prog="sayinv", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def with_job(p, required=True):
        p.add_argument("--job", required=required,
                       help="the job file: what this command needs from the register")
        return p

    with_job(sub.add_parser("status")).set_defaults(fn=cmd_status)
    with_job(sub.add_parser("labels")).set_defaults(fn=cmd_labels)
    p = with_job(sub.add_parser("missing"))
    p.add_argument("--for", dest="for_type", choices=["invoice", "quote"],
                   help="also include what that document type needs")
    p.set_defaults(fn=cmd_missing)
    p = sub.add_parser("config")
    cs = p.add_subparsers(dest="config_cmd", required=True)
    s = with_job(cs.add_parser("set"))
    s.add_argument("field", help="e.g. issuer.short_name, currency, payment.iban")
    s.add_argument("value", nargs="+", help="the value; several arguments become several lines")
    s.add_argument("--for", dest="for_type", choices=["invoice", "quote"],
                   help="which document type the remaining steps are for")
    s.set_defaults(fn=cmd_config)
    p = sub.add_parser("logo")
    p.add_argument("file")
    p.set_defaults(fn=cmd_logo)
    p = with_job(sub.add_parser("template"), required=False)
    p.add_argument("--print-plugin", metavar="FILE",
                   help="write the plugin's template to FILE, to start an edit from")
    p.add_argument("--stamp", metavar="FILE",
                   help="describe an edited template FILE as the meta/template entry")
    p.set_defaults(fn=cmd_template)
    p = with_job(sub.add_parser("next-number"))
    p.add_argument("type", choices=list(FOLDERS))
    p.add_argument("--date")
    p.set_defaults(fn=cmd_next_number)
    p = sub.add_parser("fx")
    p.add_argument("base")
    p.add_argument("to")
    p.add_argument("--date", help="YYYY-MM-DD; default: latest (ECB: last 90 days only)")
    p.add_argument("--source", default="ecb", help="rate provider: ecb (default) or hnb")
    p.set_defaults(fn=cmd_fx)
    with_job(sub.add_parser("totals")).set_defaults(fn=cmd_totals)
    p = with_job(sub.add_parser("preview"))
    p.add_argument("--placeholders", action="store_true",
                   help="mark missing seller/buyer/payment data with placeholders (a sample)")
    p.add_argument("--out", help="PDF path (default: a new temporary folder)")
    p.set_defaults(fn=cmd_preview)
    p = with_job(sub.add_parser("issue"))
    p.add_argument("--allow-date", action="store_true", help="accept an issue_date other than today")
    p.add_argument("--out", help="PDF path (default: a new temporary folder)")
    p.set_defaults(fn=cmd_issue)
    with_job(sub.add_parser("from-quote")).set_defaults(fn=cmd_from_quote)
    p = with_job(sub.add_parser("render"))
    p.add_argument("--out", help="PDF path (default: a new temporary folder)")
    p.set_defaults(fn=cmd_render)
    p = with_job(sub.add_parser("items"))
    p.add_argument("--buyer", help="only items billed to buyers whose name contains this")
    p.set_defaults(fn=cmd_items)

    args = ap.parse_args()
    if args.cmd == "template" and not (args.print_plugin or args.stamp or args.job):
        ap.error("template needs --job, --print-plugin or --stamp")
    try:
        args.fn(args)
    except UserError as e:
        emit({"ok": False, "error": str(e)})
        sys.exit(2)


if __name__ == "__main__":
    main()
