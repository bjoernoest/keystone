"""Benchmark (WP11): every scenario meets its ground truth; Plumbline beats both baselines."""
import pytest

from plumbline.bench import BENCH_DIR, SCENARIOS, score_scenario, synthetic


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario_matches_expected_and_ground_truth(name, tmp_path):
    sc, scores, diffs = score_scenario(BENCH_DIR / "scenarios" / f"{name}.yaml", tmp_path / name)
    assert diffs == []
    by = {s.strategy: s for s in scores}
    assert by["plumbline"].missed == 0 and by["plumbline"].wasted == 0
    assert by["redo-everything"].wasted == len(sc["tasks"]) - len(sc["truly_affected"])
    assert by["redo-nothing"].missed == len(sc["truly_affected"])


def test_editorial_fix_costs_one_recheck_and_no_rework(tmp_path):
    _, scores, _ = score_scenario(BENCH_DIR / "scenarios" / "editorial-fix.yaml", tmp_path / "e")
    plumbline = next(s for s in scores if s.strategy == "plumbline")
    assert plumbline.re_checks == 1 and not plumbline.redone


def test_synthetic_graphs():
    by = {s.strategy: s for s in synthetic(n_graphs=10)}
    assert by["plumbline"].missed == 0 and by["plumbline"].wasted == 0
    assert by["redo-everything"].wasted > 0 and by["redo-nothing"].missed > 0
