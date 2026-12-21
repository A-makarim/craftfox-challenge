"""Event -> structured intent. In production this is a structured-output LLM call.

Offline runs replay hand-annotated fixtures (data/extraction_fixtures.json). Each fixture is bound to
the sha256 of the transcript it was annotated from; a changed transcript is a cache MISS and the
event becomes a clarification, never a silently replayed stale quantity. Fixtures hold only what was
said (mentions, quantities, units, waste, geometry, edits) — SKUs only when spoken or scanned.
Catalog resolution, prices and outcomes are computed in code.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

EXTRACTION_VERSION = "intent-v1"


@dataclass(frozen=True)
class Mention:
    query: str | None  # free-text product description as spoken
    sku: str | None  # only when explicitly spoken / typed
    ean: str | None  # only from a barcode scan
    qty: Decimal
    unit: str  # "m2" (area), "m" (linear), "pcs" (fixed count of packs/pieces)
    waste_bps: int = 0


@dataclass(frozen=True)
class Intent:
    mentions: tuple[Mention, ...] = ()
    removals: tuple[str, ...] = ()  # queries of items to remove
    updates: tuple[Mention, ...] = ()  # new quantity for an existing item (matched by product)
    geometry: dict[str, Any] | None = None  # {"dims_m": [a, b], "stated_m2": x}
    csv_export: bool = False
    cache: str = "HIT"  # HIT | MISS | NOT_NEEDED


def transcript_key(text: str) -> str:
    return hashlib.sha256(f"{EXTRACTION_VERSION}|{text}".encode()).hexdigest()[:16]


def load_fixtures(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    fixtures: dict[str, Any] = data["fixtures"]
    return fixtures


def _mention(d: dict[str, Any]) -> Mention:
    return Mention(d.get("query"), d.get("sku"), d.get("ean"), Decimal(str(d["qty"])), d["unit"], int(d.get("waste_bps", 0)))


def extract(event: dict[str, Any], fixtures: dict[str, Any]) -> Intent:
    etype = event["type"]
    if etype == "BARCODE_SCAN":  # structured already, no language model needed
        return Intent(mentions=(Mention(None, None, event["ean13"], Decimal(str(event["requested_m2_net"])), "m2",
                                        int(event.get("waste_bps", 0))),), cache="NOT_NEEDED")
    if etype not in ("VOICE_ASR", "VOICE_DELTA"):
        return Intent(cache="NOT_NEEDED")
    fx = fixtures.get(transcript_key(event["transcript"]))
    if fx is None:
        return Intent(cache="MISS")
    return Intent(
        mentions=tuple(_mention(m) for m in fx.get("mentions", [])),
        removals=tuple(fx.get("removals", [])),
        updates=tuple(_mention(m) for m in fx.get("updates", [])),
        geometry=fx.get("geometry"),
        csv_export=bool(fx.get("csv_export", False)),
    )


@dataclass
class FixtureSource:
    """Helper used once to author fixtures keyed by transcript hash (kept for reproducibility)."""
    items: dict[str, Any] = field(default_factory=dict)

    def add(self, transcript: str, annotation: dict[str, Any]) -> None:
        self.items[transcript_key(transcript)] = {"transcript": transcript, **annotation}
