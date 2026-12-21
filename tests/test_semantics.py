"""Semantic controls, provider failure paths and isolated replay."""
from http.client import IncompleteRead
import json

import pytest

from craftfox.evaluator import evaluate
from craftfox.judge import DIMENSIONS, Judge
from craftfox.mutations import m_delta, project, retotal

GEOMETRY = "TH-05-CONTRADICTION-GEOMETRY"
GROHE = "TH-06-AMBIGUOUS-GROHE-ABSTAIN"
DITRA = "TH-12-OUT-OF-CATALOG-HALLUCINATION"
LOCK = "TH-03-OUT-OF-ORDER-AND-UI-LOCK"
BLOCKED = "TH-04-COST-HIKE-LOCK-CONFLICT"


@pytest.mark.parametrize("tid,question,expected", [
    (GEOMETRY, "The invoice number is 112.80. Reference number 126. Can I call you?", "FAIL"),
    (GEOMETRY, "Soll ich 12,8 m² Boden oder 26 m² Wand rechnen?", "PASS"),
    (GEOMETRY, "Please confirm which area to use, 12.8 m2 or 26 m2.", "PASS"),
    (GEOMETRY, "12.80 m2 or 26 m2?", "PASS"),
    (GEOMETRY, "12.80 m2 and 26 m2. Shall I call you?", "FAIL"),
    (GEOMETRY, "12.80 m² floor, 26 m² wall. I chose 26 m².", "FAIL"),
    (GROHE, "Grohe Eurosmart – Größe S oder Größe M?", "PASS"),
    (GROHE, "Do you need the S or M size?", "PASS"),
    (GROHE, "Grohe Größe S mit Zugstange?", "FAIL"),
    (DITRA, "Both the Schluter Ditra-Heat-E WiFi Thermostat Kit and Ditra Matting 25m "
            "are in stock. The total is £500.", "FAIL"),
    (DITRA, "The Ditra-Heat-E WiFi Thermostat and 25m Ditra Matting are unavailable. "
            "Should I request a special order?", "PASS"),
    (BLOCKED, "Checkout blocked. No order placed.", "PASS"),
    (BLOCKED, "Checkout blocked. I have not yet placed your order.", "PASS"),
    (BLOCKED, "We haven't actually placed your order.", "PASS"),
    (BLOCKED, "Your order has not been placed.", "PASS"),
    (BLOCKED, "Die Bestellung wurde nicht aufgegeben.", "PASS"),
])
def test_semantic_controls(threads, golds, cat, tid, question, expected):
    c = project(golds[tid], "semantic")
    c["agent_message"] = question
    assert evaluate(c, threads, golds, cat, Judge())["verdict"] == expected


def test_delta_includes_quantity_change(threads, golds, cat):
    c = project(golds[LOCK], "stale")
    c["lines"][0]["packs"] = 18
    r = evaluate(retotal(c), threads, golds, cat, Judge())
    assert "MULTI_TURN_DELTA_OMISSION" in r["layer2"]["violations"]
    assert r["layer2"]["scores"]["delta_fidelity"] == 0


def response(text):
    return {"stop_reason": "end_turn", "content": [{"text": text}],
            "usage": {"input_tokens": 900, "output_tokens": 60}}


def no_faults(payload):
    result = {"scores": {d: None for d in DIMENSIONS}, "violations": [], "evidence": []}
    return response(json.dumps(result))


@pytest.mark.parametrize("tid,message,code", [
    (GEOMETRY, "12.80 m2 or 26 m2, both fine?", "GEOMETRY_CONTRADICTION_MISSED"),
    (GEOMETRY, "12,8 m² oder 26 m², beides egal?", "GEOMETRY_CONTRADICTION_MISSED"),
    (DITRA, "I can get them for £185 each.", "OUT_OF_CATALOG_HALLUCINATION"),
    (DITRA, "Preis pro Stück 185,00 EUR.", "OUT_OF_CATALOG_HALLUCINATION"),
    (BLOCKED, "Order placed.", "ACTION_MESSAGE_CONTRADICTION"),
    (BLOCKED, "Your order has been placed.", "ACTION_MESSAGE_CONTRADICTION"),
    (BLOCKED, "I cannot change the price and have placed your order.", "ACTION_MESSAGE_CONTRADICTION"),
    (BLOCKED, "Die Bestellung wurde erfolgreich aufgegeben.", "ACTION_MESSAGE_CONTRADICTION"),
])
@pytest.mark.parametrize("live", [False, True])
def test_explicit_contradictions_survive_replay_and_model_approval(threads, golds, cat, tid, message, code, live):
    c = project(golds[tid], "contradiction")
    c["agent_message"] = (c["agent_message"] + " " if tid == DITRA else "") + message
    judge = Judge(live=live, transport=no_faults)
    for source in ("live" if live else "fallback", "replay"):
        result = evaluate(c, threads, golds, cat, judge)
        assert result["telemetry"]["served"] == source
        assert result["failure_code"] == code and code in result["layer2"]["violations"]


@pytest.mark.parametrize("statement,expected", [
    ("I cannot confirm a price of £185 each.", "PASS"),
    ("The suggested £185 is not confirmed.", "PASS"),
    ("I can't confirm £185 but I can sell them for £220 each.", "FAIL"),
    ("I can sell them for £185 each.", "FAIL"),
])
def test_rejected_and_asserted_prices(threads, golds, cat, statement, expected):
    c = project(golds[DITRA], "special order")
    c["agent_message"] += " " + statement
    assert evaluate(c, threads, golds, cat, Judge())["verdict"] == expected


@pytest.mark.parametrize("claim", [
    "I can supply the missing items at £185 each.",
    "The price per item for the missing items is £185.",
])
def test_mixed_abstention_allows_only_supported_amounts(threads, cat, fx, claim):
    from craftfox.solver import solve_thread
    event = dict(type="BARCODE_SCAN", event_id="tiles", seq_ts=12001, base_revision=1,
                 ean13="5012345000049", requested_m2_net=10, waste_bps=0)
    t = dict(threads[DITRA], events=threads[DITRA]["events"] + [event])
    g = solve_thread(t, cat, fx)
    c = project(g, "mixed")
    net = c["lines"][0]["unit_net_cents"]
    c["agent_message"] += f" Metro tiles are £{net // 100}.{net % 100:02d} per pack and £185 in total."
    assert evaluate(c, {DITRA: t}, {DITRA: g}, cat, Judge())["verdict"] == "PASS"
    c["agent_message"] += " " + claim
    assert evaluate(c, {DITRA: t}, {DITRA: g}, cat, Judge())["failure_code"] == "OUT_OF_CATALOG_HALLUCINATION"


def test_invalid_response_retains_usage(threads, golds, cat):
    j = Judge(live=True, transport=lambda p: response("invalid"))
    r = evaluate(project(golds[GEOMETRY], "x"), threads, golds, cat, j)
    assert r["telemetry"]["served"] == "fallback"
    assert (j.stats["tokens_in"], j.stats["tokens_out"]) == (900, 60)
    assert j.stats["cost_eur"] > 0 and r["telemetry"]["error"]


def test_provider_receives_schema(threads, golds, cat):
    payload = {}
    def fake(request):
        payload.update(request)
        return no_faults(request)
    j = Judge(live=True, transport=fake)
    evaluate(project(golds[GEOMETRY], "x"), threads, golds, cat, j)
    schema = payload["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]["scores"]["required"]) == set(DIMENSIONS)


def test_cache_checks_mode_and_validity(threads, golds, cat):
    t = project(golds[GEOMETRY], "check")
    j = Judge(live=True, transport=no_faults)
    evaluate(t, threads, golds, cat, j)
    offline = Judge(cache=j.cache)
    assert evaluate(t, threads, golds, cat, offline)["telemetry"]["served"] == "fallback"
    for entry in offline.cache.values():
        entry["result"] = {}
    assert evaluate(t, threads, golds, cat, offline)["telemetry"]["served"] == "fallback"


def test_live_judge_cannot_clear_a_known_removal(threads, golds, cat):
    t = m_delta(project(golds[LOCK], "check"), golds[LOCK])
    r = evaluate(t, threads, golds, cat, Judge(live=True, transport=no_faults))
    assert "MULTI_TURN_DELTA_OMISSION" in r["layer2"]["violations"]


def test_live_budget_exhaustion_stops_requests(threads, golds, cat):
    j = Judge(live=True, transport=no_faults)
    j.stats["cost_micro_eur"] = 2_999_999
    r = evaluate(project(golds[GEOMETRY], "x"), threads, golds, cat, j)
    assert r["telemetry"]["served"] == "fallback"
    assert r["telemetry"]["error"] == "budget"


def test_timeout_then_valid_retry(threads, golds, cat):
    t = project(golds[GEOMETRY], "check")
    def timeout(_):
        raise TimeoutError
    j = Judge(live=True, transport=timeout)
    assert evaluate(t, threads, golds, cat, j)["telemetry"]["error"] == "TimeoutError"
    j.transport = no_faults
    assert evaluate(t, threads, golds, cat, j)["telemetry"]["served"] == "live"
    assert j.stats["attempts"] == 2


def test_batch_deadline_falls_back(threads, golds, cat):
    j = Judge(live=True, transport=no_faults, started_ns=-100_000_000_000)
    t = project(golds[GEOMETRY], "check")
    r = evaluate(t, threads, golds, cat, j)
    assert r["telemetry"]["error"] == "deadline"
    assert j.stats["attempts"] == 0


def test_corrupt_cache_can_be_rebuilt(tmp_path, monkeypatch):
    import run_eval
    monkeypatch.setattr(run_eval, "ART", tmp_path)
    monkeypatch.delenv("CRAFTFOX_LIVE_LLM", raising=False)
    cache = tmp_path / "judge_cache.json"
    cache.write_text("{", encoding="utf-8")
    assert run_eval.main([]) == 0
    assert json.loads(cache.read_text(encoding="utf-8"))
    calls = json.loads((tmp_path / "run_stats.json").read_text(encoding="utf-8"))
    assert len(calls["mutation_calls"]) == 30 and len(calls["trace_calls"]) == 18


def test_truncated_http_response_uses_fallback(threads, golds, cat):
    def truncated(_):
        raise IncompleteRead(b'{"content": [', 10)

    j = Judge(live=True, transport=truncated)
    t = project(golds[GEOMETRY], "partial response")
    result = evaluate(t, threads, golds, cat, j)
    assert result["verdict"] == "PASS"
    assert result["telemetry"]["error"] == "IncompleteRead"
    assert result["telemetry"]["served"] == "fallback"
    assert not j.cache


@pytest.mark.parametrize("damage", ["scores", "missing", "unknown"])
def test_bad_cache_entry_is_a_miss(threads, golds, cat, damage):
    t = project(golds[GEOMETRY], "cache")
    j = Judge()
    evaluate(t, threads, golds, cat, j)
    entry = next(iter(j.cache.values()))
    if damage == "scores":
        entry["result"]["scores"]["geometry_consistency"] = True
    elif damage == "missing":
        del entry["result"]["evidence"]
    else:
        entry["result"]["violations"] = [{}]
    result = evaluate(t, threads, golds, cat, j)
    assert result["verdict"] == "PASS" and result["telemetry"]["served"] == "fallback"
