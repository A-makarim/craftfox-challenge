# CraftFox reference solver and pre-deploy verifier

A local, reproducible solution to the [engineering challenge](CHALLENGE.md). It prices German and UK material orders, checks candidate agent responses and tests whether the verifier detects 15 deliberately injected faults.

## Run

From the repository root with Python 3.10 or later, run

```sh
python run_eval.py
```

The default command uses the standard library and requires no credentials. It creates `artifacts/` if needed. With the supplied inputs, expect **12 solved threads, 5 PASS / 13 FAIL and 15/15 mutations killed**. The 13 failures are intentionally flawed candidate responses. The command succeeds when the mutation gate passes.

| Output | What to inspect |
|---|---|
| [Solved threads](artifacts/solved_threads.json) | Product groups, pack choices, cents, event decisions, field locks and nonbinding outcomes |
| [Trace verdicts](artifacts/trace_verdicts.json) | Primary and secondary codes, deterministic evidence and four semantic scores |
| [Mutation report](artifacts/mutation_report.md) | Passing baseline, injected change, expected layer, observed cause and kill status |

A score of 100 means the criterion is satisfied. A null score means it does not apply. A correct refusal to checkout can pass. Live usage, latency and cache statistics go to local `artifacts/run_stats.json`, separate from the reproducible outputs.

## Two cases worth inspecting

- **TH-03** receives a quantity correction before a manual edit arrives. In timestamp order the lock precedes the correction. The final order keeps the 50000-cent deposit, removes the skirting and buys 23 cartons at 7488. Without the price lock, buying 24 would activate a cheaper tier. That is why locks enter the optimizer.
- **TR-17** buys nine small adhesive bags for £87.21. Two 20 kg bags plus one 5 kg bag deliver the same 45 kg for £56.25. The verifier reports both a suboptimal basket and the incorrect UK tax rate. Separate mutations test each cause.

## Verify

```sh
python run_eval.py --self-test-mutations
python scripts/bench.py
python -m pip install pytest mypy
python -m pytest -q
python -m mypy --strict
```

The self-test exits nonzero for a survivor, invalid baseline, exception, missing fault or wrong detection layer. The benchmark pairs each of 540 structured requests with a complete and incomplete response and checks distinct content, outcomes, elapsed time and offline operation. [CI](.github/workflows/ci.yml) runs on Python 3.10 and 3.13 and checks artifact drift.

## Inputs and judge modes

The original brief and three input files are preserved byte for byte. [Extraction fixtures](data/extraction_fixtures.json) are manually specified readings of the supplied transcripts. They contain quantities, mentions and edits. The solver resolves products and determines prices and actions. Run `python scripts/build_extraction_fixtures.py --check` to audit the fixtures. A new transcript without an annotation triggers clarification.

The offline semantic rubric uses catalog and conversation facts. Its English and German rules cover benchmark patterns, including contradictions between a message and the checkout state. Unfamiliar phrasing can produce missed or spurious findings. Tests simulate both providers and force the default run offline.

### Optional live judge

For one billable OpenAI check, supply `OPENAI_API_KEY` in the environment or in a local, ignored `.env` at the repository root. Run `python scripts/check_openai.py --live`. It sends only a synthetic geometry example to GPT-5.4 nano, validates the response and replays it from memory with networking disabled. It exits unsuccessfully on fallback or a wrong score and leaves submission files untouched. A successful run checks one case. It does not establish accuracy across the benchmark.

Full live evaluation sends requests, relevant facts and candidate content to the chosen provider and may incur charges. Set `CRAFTFOX_LIVE_LLM=1` in the process environment and choose a provider before running `python run_eval.py`.

| Environment setting | API | Credential |
|---|---|---|
| `CRAFTFOX_PROVIDER=openai` | [OpenAI Responses](https://developers.openai.com/api/docs/guides/structured-outputs) | `OPENAI_API_KEY` in the environment or local `.env` |
| `CRAFTFOX_PROVIDER=anthropic` (default) | [Anthropic Messages](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) | `ANTHROPIC_API_KEY` in the environment |

Only the OpenAI key is read from the file. The file cannot enable live mode. A missing credential leaves the CLI offline. Invalid or incomplete replies fall back to the rubric. Offline results and each provider have separate cache keys. Clear the live flag and run `python run_eval.py --no-cache` to regenerate the deterministic artifacts. Per-run timing and estimated costs stay in the local `artifacts/run_stats.json`.

See [ARCHITECTURE.md](ARCHITECTURE.md) for rounding, discount and lock decisions, replay and the cost envelope.
