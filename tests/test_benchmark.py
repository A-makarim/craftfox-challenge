from craftfox.judge import Judge
from scripts.bench import check_pair, scenarios


def test_benchmark_distinctness_and_verdicts(cat):
    requests = list(scenarios(cat))
    keys = {(t["market"], t["events"][0]["ean13"], t["events"][0]["requested_m2_net"]) for t in requests}
    assert len(keys) == len(requests) >= 500
    judge = Judge()
    # Include adjacent requests that may have the same rounded packs.
    for t in requests[:2] + requests[-2:]:
        check_pair(t, cat, judge)
    assert (len(judge.cache), judge.stats["attempts"]) == (8, 0)
