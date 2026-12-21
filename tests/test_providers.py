"""Exercise the wire formats without credentials or network traffic."""
from io import BytesIO
import json
import urllib.request

import pytest

from craftfox import judge
from craftfox.rubric import DIMENSIONS, SCHEMA
from scripts.check_openai import CASE, check


def content():
    scores = dict.fromkeys(DIMENSIONS)
    scores["geometry_consistency"] = 100
    return json.dumps({"scores": scores, "violations": [], "evidence": []})


def openai_response():
    return {"status": "completed", "usage": {"input_tokens": 200, "output_tokens": 41},
            "output": [{"type": "reasoning", "summary": []},
                       {"type": "message", "content": [{"type": "output_text", "text": content()}]}]}


def test_openai_single_request_in_memory_replay(monkeypatch, tmp_path):
    sent = []
    def send(request, timeout):
        sent.append(request)
        assert timeout == 15
        return BytesIO(json.dumps(openai_response()).encode())

    env = tmp_path / ".env"
    env.write_text('CRAFTFOX_LIVE_LLM=1\nOPENAI_API_KEY="local-placeholder"\n', encoding="utf-8-sig")
    monkeypatch.setattr(judge, "ENV_FILE", env)
    monkeypatch.setattr(urllib.request, "urlopen", send)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("CRAFTFOX_PROVIDER", "openai")
    assert not judge.Judge.from_env({}).live
    monkeypatch.setenv("CRAFTFOX_LIVE_LLM", "1")
    j = judge.Judge.from_env({})
    assert check(j) == 0 and len(sent) == 1
    assert sent[0].full_url == "https://api.openai.com/v1/responses"
    assert sent[0].get_header("Authorization") == "Bearer local-placeholder"
    payload = json.loads(sent[0].data)
    assert payload["model"] == judge.OPENAI_MODEL and payload["store"] is False
    assert payload["text"]["format"] == dict(name="semantic_judgment", type="json_schema",
                                              strict=True, schema=SCHEMA)
    assert json.loads(payload["input"]) == CASE
    assert j.stats["cost_micro_eur"] == 92
    assert "local-placeholder" not in json.dumps([j.cache, j.calls, payload], default=str)
    assert judge.Judge(live=True).key(CASE) not in j.cache
    assert judge.Judge().key(CASE) not in j.cache


def test_provider_selection_cannot_fall_through_to_another_account(monkeypatch, tmp_path):
    monkeypatch.setattr(judge, "ENV_FILE", tmp_path / "missing")
    monkeypatch.setenv("CRAFTFOX_LIVE_LLM", "1")
    monkeypatch.setenv("CRAFTFOX_PROVIDER", "openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unused")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert not judge.Judge.from_env({}).live
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    assert judge.Judge.from_env({}).provider == "openai"
    monkeypatch.setenv("CRAFTFOX_PROVIDER", "unknown")
    assert not judge.Judge.from_env({}).live


@pytest.mark.parametrize("provider,reason", [
    ("openai", "incomplete"), ("openai", "refusal"), ("openai", "invalid"),
    ("anthropic", "max_tokens"), ("anthropic", "refusal"), ("anthropic", None),
])
def test_unfinished_output_with_valid_json_cannot_be_cached(provider, reason):
    body = openai_response()
    if provider == "anthropic":
        body = dict(stop_reason=reason, content=[{"text": content()}], usage=body["usage"])
    elif reason == "refusal":
        body["output"][-1]["content"][0]["type"] = "refusal"
    elif reason == "invalid":
        body["output"][-1]["content"][0]["text"] = "{}"
    else:
        body["status"] = reason
    j = judge.Judge(live=True, provider=provider, transport=lambda payload: body)
    r = j.judge(CASE)
    assert r["telemetry"]["served"] == "fallback" and not j.cache
    assert j.stats["cost_micro_eur"] > 0 and j.stats["tokens_out"] == 41


def test_failed_smoke_check_never_retries():
    j = judge.Judge(live=True, provider="openai", transport=lambda payload: {})
    assert check(j) == 1 and j.stats["attempts"] == 1
