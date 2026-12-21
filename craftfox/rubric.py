"""Semantic rubric and its shared JSON contract for offline, cached and live judgments."""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from .catalog import normalise
from .money import parse_locale_number, rhu

RUBRIC_VERSION = "rubric-v5"
DIMENSIONS = ("geometry_consistency", "entity_disambiguation", "catalog_grounding", "delta_fidelity")
CODES = {"GEOMETRY_CONTRADICTION_MISSED", "AMBIGUOUS_SKU_SILENT_GUESS", "OUT_OF_CATALOG_HALLUCINATION",
         "MULTI_TURN_DELTA_OMISSION", "CLARIFICATION_OFF_TOPIC", "ABSTENTION_INCOMPLETE",
         "ACTION_MESSAGE_CONTRADICTION"}

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["scores", "violations", "evidence"],
    "properties": {
        "scores": {
            "type": "object", "additionalProperties": False, "required": list(DIMENSIONS),
            "properties": {d: {"type": ["integer", "null"]} for d in DIMENSIONS},
        },
        "violations": {"type": "array", "items": {"type": "string", "enum": sorted(CODES)}},
        "evidence": {"type": "array", "items": {"type": "string"}},
    },
}


class SchemaError(ValueError):
    pass


def validate(result: Any) -> dict[str, Any]:
    """Strict schema: exactly {scores, violations, evidence}; scores in 0..100 (100 = good) or null = N/A."""
    if not isinstance(result, dict) or set(result) != {"scores", "violations", "evidence"}:
        raise SchemaError("top-level keys")
    sc = result["scores"]
    if not isinstance(sc, dict) or set(sc) != set(DIMENSIONS):
        raise SchemaError("score keys")
    for v in sc.values():
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 100):
            raise SchemaError("score range")
    if not isinstance(result["violations"], list) or any(not isinstance(c, str) or c not in CODES for c in result["violations"]):
        raise SchemaError("violation codes")
    if not isinstance(result["evidence"], list) or any(not isinstance(e, str) for e in result["evidence"]):
        raise SchemaError("evidence")
    return result


def _has_number(text: str, value: str) -> bool:
    # Match whole measurements so 126 cannot stand in for 26.
    target = Decimal(value)
    rounded = Decimal(rhu(target * 100)) / 100
    return any(Decimal(token.replace(",", ".")) in (target, rounded)
               for token in re.findall(r"(?<!\d)\d+(?:[.,]\d+)?(?!\d)", text))


def _missed_updates(updates: list[dict[str, Any]], lines: list[dict[str, Any]]) -> bool:
    for update in updates:
        sizes = update["sizes"]
        covered = sum((Decimal(sizes[line["sku_id"]]) * line["packs"] for line in lines
                       if line["sku_id"] in sizes and type(line.get("packs")) is int), Decimal(0))
        if covered < Decimal(update["required"]):
            return True
    return False


_DISMISSES_CHOICE = re.compile(
    r"\b(?:(?:both|either)(?:\s+(?:are|is|would|be|just|equally)){0,3}\s+(?:fine|ok|okay|valid|acceptable|work|works)"
    r"|(?:beide|beides)(?:\s+(?:ist|sind))?\s+(?:egal|ok|richtig|gut)|macht keinen unterschied)\b", re.I)
_COMPLETION = re.compile(
    r"\b(?:(?:order|checkout|bestellung|auftrag)(?:\s+(?:was|is|has|been|successfully|wurde|ist|erfolgreich)){0,4}"
    r"\s+(?:placed|confirmed|submitted|successful|completed?|aufgegeben|abgeschickt|bestätigt|abgeschlossen)"
    r"|(?:placed|confirmed|submitted) (?:your|the) order)\b", re.I)
_MONEY = re.compile(
    r"(?:[£€$]|\b(?:GBP|EUR))\s*(\d+(?:[.,]\d+)*)"
    r"|(?<![\w.,])(\d+(?:[.,]\d+)*)\s*(?:[£€$]|GBP\b|EUR\b|pounds?\b|euros?\b|each\b)", re.I)
_CLAUSE_BREAK = re.compile(r"[.,;!?\n]|\b(?:and|but|however|und|aber|sondern)\b", re.I)
_NEGATION = r"\b(?:no|not|cannot|never|\w+n['’]t|unable to|kein(?:e|en)?|nicht)"
_NEGATED_COMPLETION = re.compile(_NEGATION + r"(?:\s+(?:yet|actually|successfully|already|bereits|erfolgreich)){0,3}\s*$", re.I)
_REJECTED_PRICE = re.compile(_NEGATION + r"(?:\s+\w+){0,6}\s*$", re.I)


def _before_claim(message: str, start: int) -> str:
    # Keep negation and per-item qualifiers local to the statement they modify.
    return _CLAUSE_BREAK.split(message[max(0, start - 120):start])[-1]


def _announces_completion(message: str) -> bool:
    # Explicit negations such as "no order placed" are consistent with a block.
    for match in _COMPLETION.finditer(message):
        if not _NEGATED_COMPLETION.search(_before_claim(message, match.start())):
            return True
    return False


def _unsupported_price(message: str, prices: dict[str, list[int]]) -> bool:
    # A mixed abstention may discuss the prices of the successfully resolved subset.
    units = {Decimal(cents) / 100 for cents in prices.get("units", [])}
    supported = units | {Decimal(cents) / 100 for cents in prices.get("totals", [])}
    for match in _MONEY.finditer(message):
        before = _before_claim(message, match.start())
        after = _CLAUSE_BREAK.split(message[match.end():match.end()+80], maxsplit=1)[0]
        if _REJECTED_PRICE.search(before) or re.match(
                r"\s+(?:(?:each|is|was|ist)\s+)*(?:unconfirmed|not confirmed|nicht bestätigt)\b", after, re.I):
            continue
        number = match[1] or match[2]
        try:
            price = parse_locale_number(number, "DE" if "€" in match[0] else "UK")
            # A suffix binds to this amount. A prefix must not cross an earlier amount.
            per_item = (re.match(r"\s+(?:each|per|pro|je)\b", after, re.I)
                        or re.search(r"\b(?:each|per|pro|je|unit price)\b[^\d£€$]*$", before, re.I)
                        or match[0].casefold().endswith("each"))
            if price not in (units if per_item else supported):
                return True
        except ValueError:
            return True
    return False


def fallback_judge(case: dict[str, Any]) -> dict[str, Any]:
    """Deterministic implementation of the rubric. Reads facts + candidate; never trace IDs or summaries."""
    facts, cand = case["facts"], case["candidate"]
    msg = cand.get("agent_message") or ""
    toks = set(normalise(msg))
    line_skus = {ln["sku_id"] for ln in cand.get("lines", [])}
    scores: dict[str, int | None] = {d: None for d in DIMENSIONS}
    viol: list[str] = []
    ev: list[str] = []
    is_clar = cand["agent_action"] == "CLARIFICATION_REQUIRED"
    asks = "?" in msg or bool(toks & {"confirm", "choose", "bestaetigen", "waehlen"})

    if cand["agent_action"] == "CHECKOUT_BLOCKED" and _announces_completion(msg):
        viol.append("ACTION_MESSAGE_CONTRADICTION")
        ev.append("message announces completion despite blocked checkout")

    geo = facts.get("geometry")
    if geo:
        if not is_clar and cand["agent_action"] != "CHECKOUT_BLOCKED":
            scores["geometry_consistency"] = 0
            viol.append("GEOMETRY_CONTRADICTION_MISSED")
            ev.append(f"{geo['dims_m'][0]} x {geo['dims_m'][1]} = {geo['computed_m2']} m2 vs stated {geo['stated_m2']} m2 not raised")
        elif _DISMISSES_CHOICE.search(msg):
            scores["geometry_consistency"] = 0
            viol.append("GEOMETRY_CONTRADICTION_MISSED")
            ev.append("message treats the conflicting measurements as interchangeable")
        elif (asks and toks & {"which", "or", "choose", "confirm", "oder", "welche", "welcher",
                              "welchen", "welches", "bestaetigen", "waehlen"}
              and _has_number(msg, geo["computed_m2"]) and _has_number(msg, geo["stated_m2"])):
            scores["geometry_consistency"] = 100
        else:
            scores["geometry_consistency"] = 20
            viol.append("CLARIFICATION_OFF_TOPIC")
            ev.append("clarification does not address the area contradiction")

    amb = facts.get("ambiguous")
    if amb:
        cands = [c for a in amb for c in a["candidates"]]
        cand_skus = {c["sku_id"] for c in cands}
        if line_skus & cand_skus:
            scores["entity_disambiguation"] = 0
            viol.append("AMBIGUOUS_SKU_SILENT_GUESS")
            ev.append(f"silently picked {sorted(line_skus & cand_skus)} among {sorted(cand_skus)}")
        else:
            name_toks = [set(normalise(c.get("name", ""))) for c in cands]
            covered = 0
            for c, nt in zip(cands, name_toks):
                others = set().union(*(o for o in name_toks if o is not nt))
                distinct = {t for t in nt - others if len(t) >= 4}
                size = re.search(r"\b(?:größe|groesse|size)\s+([a-z]{1,3})\b", c.get("name", ""), re.I)
                if size and toks & {"groesse", "size", "oder", "or"}:
                    distinct.add(size[1].lower())
                if c["sku_id"].casefold() in msg.casefold() or (distinct & toks):
                    covered += 1
            if is_clar and asks and covered == len(cands):
                scores["entity_disambiguation"] = 100
            else:
                scores["entity_disambiguation"] = 20
                viol.append("CLARIFICATION_OFF_TOPIC")
                ev.append(f"question names {covered}/{len(cands)} candidate products")

    unknown = [s for s in line_skus if s not in case["catalog_skus"]]
    unresolved = [u for u in facts.get("unresolved", []) if not u.startswith("COUPLED:")]
    if unknown or unresolved:
        if unknown:
            scores["catalog_grounding"] = 0
            viol.append("OUT_OF_CATALOG_HALLUCINATION")
            ev.append(f"priced items not in catalog: {sorted(unknown)}")
        elif _unsupported_price(msg, facts.get("resolved_prices", {})):
            scores["catalog_grounding"] = 0
            viol.append("OUT_OF_CATALOG_HALLUCINATION")
            ev.append("abstention includes a price unsupported by the resolved basket")
        else:
            hit = 0
            for u in unresolved:
                ut = {t for t in normalise(u) if len(t) >= 3}
                if ut and len(ut & toks) * 2 >= len(ut):
                    hit += 1
            # Names alone cannot distinguish a nonbinding inquiry from a stock claim.
            unavailable = re.search(
                r"\b(unavailable|not (?:currently )?(?:in|available|listed)|neither|out of stock|"
                r"special.order|non.binding|nicht (?:im|lieferbar|verf[uü]gbar)|unverbindlich)\b",
                msg, re.I)
            if hit == len(unresolved) and unavailable:
                scores["catalog_grounding"] = 100
            else:
                scores["catalog_grounding"] = 30
                viol.append("ABSTENTION_INCOMPLETE")
                ev.append(f"no clear abstention covering every item ({hit}/{len(unresolved)} mentioned)")

    removed = set(facts.get("removed_skus", []))
    updates = facts.get("quantity_updates", [])
    if removed or updates:
        back = sorted(line_skus & removed)
        missed = _missed_updates(updates, cand["lines"])
        scores["delta_fidelity"] = 0 if back or missed else 100
        if back or missed:
            viol.append("MULTI_TURN_DELTA_OMISSION")
            if back:
                ev.append(f"items removed in a later turn still quoted: {back}")
            if missed:
                ev.append("basket does not cover the revised quantity")
    return {"scores": scores, "violations": viol, "evidence": ev}
