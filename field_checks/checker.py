"""Schema, field, buyer-directory, and cross-field checks without a checksum."""

from collections import Counter
from dataclasses import dataclass
import re
import unicodedata

from guarded.checker import Probe, parse, recoverable_headers
from longitudinal.cases import DEFAULT


HEADERS = ("order_id", "location_id", "location", "country", "sku",
           "quantity", "unit_price", "line_total", "currency", "notes")
CURRENCIES = {"TW": "TWD", "CN": "CNY", "PL": "PLN", "FR": "EUR", "US": "USD"}
# Simulated buyer-maintained master data. It contains valid site aliases, no transaction values.
DIRECTORY = {
    "M17": ("TW", frozenset(("宜蘭站", "宜兰站"))),
    "O26": ("CN", frozenset(("蘇州倉", "苏州仓"))),
    "A51": ("PL", frozenset(("Łódź", "Lodz Depot"))),
    "D21": ("US", frozenset(("Redwood Hub", "Redwood East"))),
    "L72": ("FR", frozenset(("Lyon Centre",))),
}
SKU_COUNTRIES = {"BX12": frozenset(CURRENCIES), "PK90": frozenset(("FR", "US", "PL"))}
ID = re.compile(r"[A-Z][0-9]{2}-[A-Z]-[0-9]{2}", re.ASCII)
QTY = re.compile(r"[1-9][0-9]{0,3}", re.ASCII)
MONEY = re.compile(r"(?:0|[1-9][0-9]{0,5})\.[0-9]{2}", re.ASCII)
COMMON_MOJIBAKE = re.compile(r"Ã[©¨±³º¤¶]|Â[©®°]|â[€„][™œž”¦]|ï¿½")
MAX_FIELD_PROBES = 9


@dataclass(frozen=True)
class Check:
    issues: tuple[str, ...]
    registered: int

    @property
    def ok(self):
        return not self.issues

    def public(self):
        return {"issues": self.issues, "registered_rows": self.registered}


def cents(money):
    return int(money.replace(".", ""))


def check_fields(parsed: Probe, directory=DIRECTORY, *, order_id_pattern=ID) -> Check:
    if parsed.status != "ok":
        return Check((parsed.status,), 0)
    if not parsed.rows:
        return Check(("empty_rows",), 0)

    issues = set()
    registered = 0
    ids = Counter(row[0] for row in parsed.rows)
    if any(count > 1 for count in ids.values()):
        issues.add("duplicate_order_id")
    for order_id, site, location, country, sku, qty, price, total, currency, notes in parsed.rows:
        if not order_id_pattern.fullmatch(order_id):
            issues.add("invalid_order_id")
        if not location.strip() or len(location) > 80 or len(notes) > 260:
            issues.add("invalid_text_length")
        if currency != CURRENCIES.get(country):
            issues.add("country_currency_mismatch")
        if country not in SKU_COUNTRIES.get(sku, ()):
            issues.add("sku_country_mismatch")
        if QTY.fullmatch(qty) and MONEY.fullmatch(price) and MONEY.fullmatch(total):
            if int(qty) * cents(price) != cents(total):
                issues.add("line_total_mismatch")
        else:
            issues.add("invalid_quantity_or_money")

        if site in directory:
            master_country, names = directory[site]
            if country != master_country or unicodedata.normalize("NFC", location.strip()) not in names:
                issues.add("site_directory_mismatch")
            else:
                registered += 1
        elif site != "TEMP":
            issues.add("unregistered_site_id")
        for text in (location, notes):
            if ("\ufffd" in text or COMMON_MOJIBAKE.search(text)
                    or any(unicodedata.category(char) in ("Cc", "Cf", "Cs")
                           and char not in "\r\n\t" for char in text)):
                issues.add("text_corruption_marker")
    return Check(tuple(sorted(issues)), registered)


@dataclass(frozen=True)
class Outcome:
    status: str
    accepted_setting: str | None
    rows: tuple | None
    first_check: Check
    plausible_settings: tuple[str, ...]
    probes: tuple
    evidence_setting: str | None

    def public(self):
        return {"status": self.status, "accepted_setting": self.accepted_setting,
                "first_check": self.first_check.public(), "plausible_settings": self.plausible_settings,
                "probes": self.probes, "evidence_setting": self.evidence_setting}


def canonical_setting(task, setting):
    if setting.startswith("utf-8-sig+") and not task.payload.startswith(b"\xef\xbb\xbf"):
        return setting.replace("utf-8-sig+", "utf-8+", 1)
    return setting


def try_field_rules(task, default, first, inspect=check_fields, read_setting=None):
    if read_setting is None:
        def read_setting(setting):
            return default if setting == DEFAULT else parse(task, setting)
    if task.payload is not None:
        first = canonical_setting(task, first)
    initial_setting = DEFAULT if first == "keep" else first
    initial_parse = read_setting(initial_setting)
    initial_check = inspect(initial_parse)
    if task.payload is None:
        return Outcome("missing", None, None, initial_check, (), (), None)

    discovered = tuple(recoverable_headers(task, prefix_bytes=512))
    available = (initial_setting, *discovered) if initial_setting != "stop" else discovered
    settings = tuple(dict.fromkeys(canonical_setting(task, setting) for setting in available))
    probes = []
    passing = {}
    for setting in settings[:MAX_FIELD_PROBES]:
        if setting == initial_setting:
            parsed = initial_parse
        else:
            parsed = read_setting(setting)
        checked = inspect(parsed)
        probes.append({"setting": setting, **checked.public()})
        if checked.ok:
            passing[setting] = (parsed.rows, checked.registered)

    choices = tuple(passing)
    if len(settings) > MAX_FIELD_PROBES:
        return Outcome("incomplete_search_hold", None, None, initial_check, choices, tuple(probes), None)
    if not choices:
        return Outcome("rules_rejected", None, None, initial_check, choices, tuple(probes), None)
    if len({rows for rows, _ in passing.values()}) > 1:
        return Outcome("ambiguous_content_hold", None, None, initial_check, choices, tuple(probes), None)
    choice = choices[0]
    rows, registered = passing[choice]
    evidence = choice if len(choices) == 1 and registered == len(rows) else None
    return Outcome("accepted_by_rules", choice, rows, initial_check, choices, tuple(probes), evidence)
