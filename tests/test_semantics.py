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


@pytest.mark.parametrize("tid,question,expected", [
    (GEOMETRY, "The invoice number is 112.80. Reference number 126. Can I call you?", "FAIL"),
    (GEOMETRY, "Soll ich 12,8 m² Boden oder 26 m² Wand rechnen?", "PASS"),
    (GEOMETRY, "12.80 m² floor, 26 m² wall. I chose 26 m².", "FAIL"),
    (GROHE, "Grohe Eurosmart – Größe S oder Größe M?", "PASS"),
    (GROHE, "Do you need the S or M size?", "PASS"),
    (GROHE, "Grohe Größe S mit Zugstange?", "FAIL"),
    (DITRA, "Both the Schluter Ditra-Heat-E WiFi Thermostat Kit and Ditra Matting 25m "
            "are in stock. The total is £500.", "FAIL"),
    (DITRA, "The Ditra-Heat-E WiFi Thermostat and 25m Ditra Matting are unavailable. "
            "Should I request a special order?", "PASS"),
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
    return {"content": [{"text": text}], "usage": {"input_tokens": 900, "output_tokens": 60}}


def no_faults(payload):
    result = {"scores": {d: None for d in DIMENSIONS}, "violations": [], "evidence": []}
    return response(json.dumps(result))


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
