from collections import Counter
from dataclasses import dataclass
import re
import unicodedata
from guarded.checker import Probe
HEADERS = ('order_id', 'location_id', 'location', 'country', 'sku', 'quantity', 'unit_price', 'line_total', 'currency', 'notes')
CURRENCIES = {'TW': 'TWD', 'CN': 'CNY', 'PL': 'PLN', 'FR': 'EUR', 'US': 'USD'}
DIRECTORY = {'M17': ('TW', frozenset(('宜蘭站', '宜兰站'))), 'O26': ('CN', frozenset(('蘇州倉', '苏州仓'))), 'A51': ('PL', frozenset(('Łódź', 'Lodz Depot'))), 'D21': ('US', frozenset(('Redwood Hub', 'Redwood East'))), 'L72': ('FR', frozenset(('Lyon Centre',)))}
SKU_COUNTRIES = {'BX12': frozenset(CURRENCIES), 'PK90': frozenset(('FR', 'US', 'PL'))}
ID = re.compile('[A-Z][0-9]{2}-[A-Z]-[0-9]{2}', re.ASCII)
QTY = re.compile('[1-9][0-9]{0,3}', re.ASCII)
MONEY = re.compile('(?:0|[1-9][0-9]{0,5})\\.[0-9]{2}', re.ASCII)
COMMON_MOJIBAKE = re.compile('Ã[©¨±³º¤¶]|Â[©®°]|â[€„][™œž”¦]|ï¿½')

@dataclass(frozen=True)
class Check:
    issues: tuple[str, ...]
    registered: int

    @property
    def ok(self):
        return not self.issues

    def public(self):
        return {'issues': self.issues, 'registered_rows': self.registered}

def cents(money):
    return int(money.replace('.', ''))

def check_fields(parsed: Probe, directory=DIRECTORY, *, order_id_pattern=ID) -> Check:
    if parsed.status != 'ok':
        return Check((parsed.status,), 0)
    if not parsed.rows:
        return Check(('empty_rows',), 0)
    issues = set()
    registered = 0
    ids = Counter((row[0] for row in parsed.rows))
    if any((count > 1 for count in ids.values())):
        issues.add('duplicate_order_id')
    for order_id, site, location, country, sku, qty, price, total, currency, notes in parsed.rows:
        if not order_id_pattern.fullmatch(order_id):
            issues.add('invalid_order_id')
        if not location.strip() or len(location) > 80 or len(notes) > 260:
            issues.add('invalid_text_length')
        if currency != CURRENCIES.get(country):
            issues.add('country_currency_mismatch')
        if country not in SKU_COUNTRIES.get(sku, ()):
            issues.add('sku_country_mismatch')
        if QTY.fullmatch(qty) and MONEY.fullmatch(price) and MONEY.fullmatch(total):
            if int(qty) * cents(price) != cents(total):
                issues.add('line_total_mismatch')
        else:
            issues.add('invalid_quantity_or_money')
        if site in directory:
            master_country, names = directory[site]
            if country != master_country or unicodedata.normalize('NFC', location.strip()) not in names:
                issues.add('site_directory_mismatch')
            else:
                registered += 1
        elif site != 'TEMP':
            issues.add('unregistered_site_id')
        for text in (location, notes):
            if '�' in text or COMMON_MOJIBAKE.search(text) or any((unicodedata.category(char) in ('Cc', 'Cf', 'Cs') and char not in '\r\n\t' for char in text)):
                issues.add('text_corruption_marker')
    return Check(tuple(sorted(issues)), registered)
