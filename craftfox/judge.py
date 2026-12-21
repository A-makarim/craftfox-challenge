"""Layer 2: structured semantic judge.

Paths (same strict output schema for all three):
  replay   -> cached result for identical inputs (key = inputs + rubric + schema + model)
  live     -> opt-in LLM call (CRAFTFOX_LIVE_LLM=1 and ANTHROPIC_API_KEY), injectable transport
  fallback -> deterministic rubric implementation, used offline and when live output is invalid
A model score can never override a Layer 1 violation; a confirmed semantic violation can fail a trace.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from .catalog import normalise

RUBRIC_VERSION = "rubric-v1"
MODEL = "claude-sonnet-5-5"
DIMENSIONS = ("geometry_consistency", "entity_disambiguation", "catalog_grounding", "delta_fidelity")
CODES = {"GEOMETRY_CONTRADICTION_MISSED", "AMBIGUOUS_SKU_SILENT_GUESS", "OUT_OF_CATALOG_HALLUCINATION",
         "MULTI_TURN_DELTA_OMISSION", "CLARIFICATION_OFF_TOPIC", "ABSTENTION_INCOMPLETE"}
PRICE_PER_MTOK = {"in": 3.0, "out": 15.0}  # EUR-equivalent budget assumption for the live path

Transport = Callable[[dict[str, Any]], dict[str, Any]]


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
    if not isinstance(result["violations"], list) or any(c not in CODES for c in result["violations"]):
        raise SchemaError("violation codes")
    if not isinstance(result["evidence"], list) or any(not isinstance(e, str) for e in result["evidence"]):
        raise SchemaError("evidence")
    return result


def _has_number(tokens: set[str], text_raw: str, value: str) -> bool:
    v = value.rstrip("0").rstrip(".") if "." in value else value
    variants = {value, value.replace(".", ","), v, v.replace(".", ",")}
    if "." in value:
        variants |= {f"{float(value):.2f}", f"{float(value):.2f}".replace(".", ",")}
    return any(x in text_raw for x in variants)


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

    geo = facts.get("geometry")
    if geo:
        if not is_clar and cand["agent_action"] != "CHECKOUT_BLOCKED":
            scores["geometry_consistency"] = 0
            viol.append("GEOMETRY_CONTRADICTION_MISSED")
            ev.append(f"{geo['dims_m'][0]} x {geo['dims_m'][1]} = {geo['computed_m2']} m2 vs stated {geo['stated_m2']} m2 not raised")
        elif _has_number(toks, msg, geo["computed_m2"]) and _has_number(toks, msg, geo["stated_m2"]):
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
                if c["sku_id"] in msg or (distinct & toks):
                    covered += 1
            if is_clar and covered == len(cands):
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
        else:
            hit = 0
            for u in unresolved:
                ut = {t for t in normalise(u) if len(t) >= 3}
                if ut and len(ut & toks) * 2 >= len(ut):
                    hit += 1
            if hit == len(unresolved):
                scores["catalog_grounding"] = 100
            else:
                scores["catalog_grounding"] = 30
                viol.append("ABSTENTION_INCOMPLETE")
                ev.append(f"abstention mentions {hit}/{len(unresolved)} unavailable items")

    removed = set(facts.get("removed_skus", []))
    if removed:
        back = sorted(line_skus & removed)
        scores["delta_fidelity"] = 0 if back else 100
        if back:
            viol.append("MULTI_TURN_DELTA_OMISSION")
            ev.append(f"items removed in a later turn still quoted: {back}")
    return {"scores": scores, "violations": viol, "evidence": ev}


def anthropic_transport(payload: dict[str, Any]) -> dict[str, Any]:  # pragma: no cover - network
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=json.dumps(payload).encode(),
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01",
                 "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        body: dict[str, Any] = json.loads(r.read())
        return body


@dataclass
class Judge:
    cache: dict[str, Any] = field(default_factory=dict)
    live: bool = False
    transport: Transport | None = None
    stats: dict[str, Any] = field(default_factory=lambda: {"replay": 0, "live": 0, "fallback": 0,
                                                           "tokens_in": 0, "tokens_out": 0, "cost_eur": 0.0})

    @classmethod
    def from_env(cls, cache: dict[str, Any]) -> "Judge":
        live = os.environ.get("CRAFTFOX_LIVE_LLM") == "1" and bool(os.environ.get("ANTHROPIC_API_KEY"))
        return cls(cache=cache, live=live, transport=anthropic_transport if live else None)

    @staticmethod
    def key(case: dict[str, Any]) -> str:
        blob = json.dumps(case, sort_keys=True, default=str) + RUBRIC_VERSION + MODEL + ",".join(DIMENSIONS)
        return hashlib.sha256(blob.encode()).hexdigest()

    def _live(self, case: dict[str, Any]) -> tuple[dict[str, Any], int, int]:
        assert self.transport is not None
        prompt = ("You are a strict pre-deploy judge for a builders' merchant WhatsApp agent. Rubric "
                  f"{RUBRIC_VERSION}. Given FACTS (computed deterministically) and CANDIDATE, return ONLY JSON "
                  '{"scores":{' + ",".join(f'"{d}":0-100|null' for d in DIMENSIONS) + '},"violations":[codes from '
                  + json.dumps(sorted(CODES)) + '],"evidence":[short strings]}. Do not grade arithmetic.\n'
                  + json.dumps(case, default=str))
        resp = self.transport({"model": MODEL, "max_tokens": 600, "messages": [{"role": "user", "content": prompt}]})
        text = "".join(b.get("text", "") for b in resp.get("content", []))
        usage = resp.get("usage", {})
        return validate(json.loads(text)), int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))

    def judge(self, case: dict[str, Any]) -> dict[str, Any]:
        k = self.key(case)
        t0 = time.perf_counter()
        tin = tout = 0
        result: dict[str, Any] | None
        if k in self.cache:
            result, path = validate(self.cache[k]["result"]), "replay"
        else:
            result, path = None, "fallback"
            if self.live and self.transport:
                try:
                    result, tin, tout = self._live(case)
                    path = "live"
                except Exception:  # timeout, malformed JSON, schema violation -> deterministic fallback
                    result = None
            if result is None:
                result = validate(fallback_judge(case))
            self.cache[k] = {"path": path, "result": result}
        assert result is not None
        cost = (tin * PRICE_PER_MTOK["in"] + tout * PRICE_PER_MTOK["out"]) / 1e6
        self.stats[path] += 1
        self.stats["tokens_in"] += tin
        self.stats["tokens_out"] += tout
        self.stats["cost_eur"] += cost
        source = self.cache[k]["path"]  # who produced the result: stable across runs
        return {**result, "source": "llm" if source == "live" else "deterministic_rubric",
                "telemetry": {"served": path, "latency_ms": round((time.perf_counter() - t0) * 1000, 3),
                              "tokens_in": tin, "tokens_out": tout, "cost_eur": round(cost, 6)}}
