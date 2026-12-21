"""Hostile DE/UK ERP catalog ingestion and sanitisation."""
from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .money import parse_locale_number, rhu, to_cents

VALID_UNITS = {"MTK", "MTR", "PCE", "PK", "KTN", "PA", "PAL", "KGM", "LTR"}
PER_M2_UNITS = {"PK", "KTN"}  # TILES in these units are priced per 1.00 m2
_NEED = re.compile(r"^(?P<cls>[A-Z0-9_]+?)_(?P<rate>\d+(?:\.\d+)?)(?:KG)?_(?P<basis>M2|BOARD)$")
_MOJIBAKE = {"Ã¶": "ö", "Ã¤": "ä", "Ã¼": "ü", "Ã–": "Ö", "Ã„": "Ä", "Ãœ": "Ü", "ÃŸ": "ß", "Ã©": "é"}
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True)
class Need:
    cls: str
    rate: Decimal  # units of the class's coverage measure per basis unit
    basis: str  # "M2" or "BOARD"


@dataclass(frozen=True)
class Product:
    sku: str
    ean: str
    market: str
    name: str  # mojibake-repaired, raw (unescaped) display name
    category: str
    unit: str
    coverage: Decimal
    cost_raw_cents: int  # as listed (per m2 for TILES PK/KTN, else per pack)
    list_raw_cents: int
    tier_threshold: int
    tier_bps: int
    status: str
    needs: tuple[Need, ...] = ()
    cls: str | None = None
    piece_measure: str | None = None

    @property
    def per_m2(self) -> bool:
        return self.category == "TILES" and self.unit in PER_M2_UNITS

    @property
    def coverage_unit(self) -> str | None:
        """Dimension covered by a pack, independent of its price basis. Unknown means count only."""
        if self.unit == "MTK" or self.per_m2 or (self.category == "TILES" and self.unit in {"PA", "PAL"}):
            return "m2"
        # An explicit piece measure in a new feed takes precedence over legacy name hints.
        if self.unit == "PCE" and self.piece_measure:
            return {"MTK": "m2", "MTR": "m"}.get(self.piece_measure)
        # This feed describes boards by area and skirting by length, both sold as pieces.
        if self.unit == "PCE" and any(n.basis == "BOARD" for n in self.needs):
            return "m2"
        if self.unit == "MTR" or (self.unit == "PCE" and self.category == "TILES"
                                  and "sockelleiste" in self.name.casefold()):
            return "m"
        return None

    def pack_cents(self, raw_cents: int) -> int:
        """Convert a listed price (or a per-m2 lock / cost override) to one pack."""
        return rhu(Decimal(raw_cents) * self.coverage) if self.per_m2 else raw_cents

    @property
    def pack_list_cents(self) -> int:
        return self.pack_cents(self.list_raw_cents)

    @property
    def pack_cost_cents(self) -> int:
        return self.pack_cents(self.cost_raw_cents)

    @property
    def active(self) -> bool:
        return self.status == "ACTIVE"


@dataclass
class Catalog:
    products: dict[str, Product]  # every parsable SKU incl. DISCONTINUED
    quarantined: dict[str, str] = field(default_factory=dict)  # sku -> reason
    version: str = ""

    def get(self, sku: str) -> Product | None:
        return self.products.get(sku)

    def by_ean(self, ean: str, market: str | None = None) -> list[Product]:
        """Resolve an EAN: ACTIVE SKUs win over DISCONTINUED on collisions.
        Several ACTIVE SKUs on one EAN are pack variants (box + pallet) and are all kept."""
        hits = [p for p in self.products.values() if p.ean == ean and (market is None or p.market == market)]
        active = [p for p in hits if p.active]
        return active if active else hits

    def class_members(self, cls: str, market: str) -> list[Product]:
        return [p for p in self.products.values() if p.cls == cls and p.market == market and p.active]

    def active_in(self, market: str) -> list[Product]:
        return [p for p in self.products.values() if p.active and p.market == market]


def repair_mojibake(s: str) -> str:
    if "Ã" not in s and "Â" not in s:
        return s
    try:
        fixed = s.encode("cp1252").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        fixed = s
        for bad, good in _MOJIBAKE.items():
            fixed = fixed.replace(bad, good)
    return unicodedata.normalize("NFC", fixed)


def csv_safe(text: str) -> str:
    """Neutralise spreadsheet formula injection for export (OWASP: prefix with ')."""
    return "'" + text if text.lstrip().startswith(_FORMULA_PREFIXES) or text.startswith(_FORMULA_PREFIXES) else text


def parse_needs(rule: str) -> tuple[tuple[Need, ...], str | None]:
    rule = rule.strip()
    if rule.startswith("NEEDS:"):
        needs = []
        for part in rule[len("NEEDS:"):].split("+"):
            m = _NEED.match(part.strip())
            if not m:
                raise ValueError(f"bad coupled rule {part!r}")
            needs.append(Need(m["cls"], Decimal(m["rate"]), m["basis"]))
        return tuple(needs), None
    if rule.startswith("CLASS:"):
        return (), rule[len("CLASS:"):].strip()
    return (), None


def load_catalog(path: Path) -> Catalog:
    raw = path.read_bytes()
    products: dict[str, Product] = {}
    quarantined: dict[str, str] = {}
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter=";"):
            sku = row["sku_id"].strip()
            market = row["market"].strip()
            unit = row["opentrans_unit"].strip()
            try:
                cost = to_cents(row["wholesale_cost_raw"], market)
                lst = to_cents(row["list_price_raw"], market)
                cov = parse_locale_number(row["pack_coverage_qty"], market)
                needs, cls = parse_needs(row["coupled_rule"])
            except ValueError as e:
                quarantined[sku] = f"PARSE_ERROR: {e}"
                continue
            if unit not in VALID_UNITS:
                quarantined[sku] = f"UNKNOWN_UNIT: {unit}"
                continue
            if cost <= 0 or lst <= 0:
                quarantined[sku] = "NON_POSITIVE_PRICE"
                continue
            if cov <= 0:
                quarantined[sku] = "NON_POSITIVE_COVERAGE"
                continue
            # NB: EAN-13 checksums are invalid on 96 of 105 rows; we do NOT quarantine on checksum.
            products[sku] = Product(
                sku=sku, ean=row["ean13"].strip(), market=market,
                name=repair_mojibake(row["name"].strip()), category=row["category"].strip(),
                unit=unit, coverage=cov, cost_raw_cents=cost, list_raw_cents=lst,
                tier_threshold=int(row["tier_packs_threshold"] or 0), tier_bps=int(row["tier_discount_bps"] or 0),
                status=row["status"].strip(), needs=needs, cls=cls,
                piece_measure=(row.get("pack_coverage_unit") or "").strip().upper() or None,
            )
    import hashlib
    return Catalog(products, quarantined, hashlib.sha256(raw).hexdigest()[:12])


# ---- text matching (deterministic product resolution) -------------------------------

def normalise(text: str) -> list[str]:
    t = unicodedata.normalize("NFC", text).lower()
    t = t.replace("ß", "ss").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    t = re.sub(r"(\d)\s*(?:x|mal|×)\s*(\d)", r"\1x\2", t)
    t = re.sub(r"(\d+x\d+)cm", r"\1", t)
    return re.findall(r"[a-z0-9]+(?:[.,][0-9]+)?(?:x[0-9]+)?[a-z]*", t)


def match_products(catalog: Catalog, query: str, market: str) -> list[Product]:
    q = set(normalise(query))
    return [p for p in catalog.active_in(market) if q and q <= set(normalise(p.name))]
