"""Authoring step for the offline extraction fixtures (what a structured-output LLM returns).

Annotations below are the human-labelled reading of each transcript: mentions, quantities,
units, waste and edits only. They are written to data/extraction_fixtures.json keyed by the
transcript hash, so the runtime never looks anything up by thread or event ID.
"""
from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from craftfox.extraction import EXTRACTION_VERSION, FixtureSource  # noqa: E402

STRAIGHT, DIAGONAL = 1000, 1500

ANNOTATIONS: dict[str, dict[str, Any]] = {
    "e101": {"mentions": [
        {"query": "Feinsteinzeug Urban Grey 60x60", "qty": "18.5", "unit": "m2", "waste_bps": STRAIGHT},
        {"query": "Sockelleiste Urban Grey", "qty": "14", "unit": "m"}],
        "accessories": ["Flexkleber C2TE"]},
    "e201": {"mentions": [{"query": "Urban Grey 60x60", "qty": "48", "unit": "m2", "waste_bps": STRAIGHT}]},
    "e301": {"mentions": [
        {"query": "Calacatta Matt 120x60", "qty": "22", "unit": "m2", "waste_bps": DIAGONAL},
        {"query": "Sockelleiste Urban Grey", "qty": "18", "unit": "pcs"}],
        "accessories": ["Nanolight S1", "Zuglaschen 4mm"]},
    "e303": {"removals": ["Sockelleiste"], "updates": [{"query": None, "qty": "28", "unit": "m2"}]},
    "e401": {"mentions": [{"sku": "CF-TILE-12060-MBL-BOX", "qty": "15", "unit": "pcs"}]},
    "e501": {"mentions": [{"query": "Wandfliese Noveda 30x60", "qty": "26", "unit": "m2"}],
             "geometry": {"dims_m": ["3.20", "4.00"], "dims_surface": "floor", "stated_m2": "26",
                          "product_surface": "wall"}},
    "e601": {"mentions": [{"query": "Grohe Eurosmart Waschtischarmatur", "qty": "6", "unit": "pcs"}]},
    "e801": {"mentions": [{"query": "Weber Flexkleber C2TE", "qty": "10", "unit": "pcs"}]},
    "e901": {"mentions": [{"query": "Urban Grey 60x60", "qty": "30", "unit": "m2", "waste_bps": STRAIGHT}],
             "accessories": ["Weber C2TE"]},
    "e1001": {"mentions": [
        {"query": "Gyproc WallBoard 12.5mm Tapered Edge", "qty": "95", "unit": "m2", "waste_bps": STRAIGHT},
        {"query": "Metro White Gloss", "qty": "11.5", "unit": "m2", "waste_bps": STRAIGHT}],
        "accessories": ["Mapei Keraquick S1"]},
    "e1101": {"mentions": [{"sku": "CF-TRAP-INJ-01", "qty": "4", "unit": "pcs"}], "csv_export": True},
    "e1201": {"mentions": [
        {"query": "Schluter Ditra-Heat-E WiFi Thermostat Kit", "qty": "8", "unit": "pcs"},
        {"query": "Ditra Matting 25m", "qty": "12", "unit": "pcs"}]},
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="validate the committed annotations without writing")
    args = parser.parse_args()
    threads = json.loads((ROOT / "data/whatsapp_event_streams.json").read_text(encoding="utf-8"), parse_float=Decimal)
    src = FixtureSource()
    for t in threads:
        for ev in t["events"]:
            if "transcript" in ev and ev["event_id"] in ANNOTATIONS:
                src.add(ev["transcript"], ANNOTATIONS[ev["event_id"]])
    out = {"version": EXTRACTION_VERSION, "fixtures": src.items}
    target = ROOT / "data/extraction_fixtures.json"
    if args.check:
        if out != json.loads(target.read_text(encoding="utf-8"), parse_float=Decimal):
            raise SystemExit("Input transcripts or annotations changed. Review extraction fixtures.")
        print(f"validated {len(src.items)} distinct transcript fixtures")
        return
    target.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8", newline="\r\n")
    print(f"wrote {len(src.items)} fixtures")


if __name__ == "__main__":
    main()
