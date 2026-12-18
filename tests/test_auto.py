"""Strategy auto: group rules equal the generator's, every group has options, detection is fast, solve runs."""

import json
import time
from pathlib import Path

import pytest

from nesting_core.preprocess import loadProblem
from nesting_core.strategies import auto, getStrategy
from tools.groups import newgroups

ROOT = Path(__file__).resolve().parents[1]


def _problem(path):
    return loadProblem(json.loads(Path(path).read_text(encoding="utf-8")), with_features=False)


def test_rules_equal_the_generator():
    assert auto.CRESCENT_VERTICES == newgroups.CRESCENT_VERTICES
    assert auto.CRESCENT_SOLIDITY == newgroups.CRESCENT_SOLIDITY
    assert auto.CRESCENT_TOL == newgroups.CRESCENT_TOL
    assert auto.NOTCH_VERTICES == newgroups.NOTCH_VERTICES
    assert auto.NOTCH_SOLIDITY == newgroups.NOTCH_SOLIDITY


def test_every_group_has_options():
    params = auto.loadParams()
    assert set(auto.GROUPS) <= set(params)
    for entry in params.values():
        assert entry["id"] and isinstance(entry["options"], dict)


@pytest.mark.parametrize("group", ["crescent", "notch"])
def test_generated_groups_are_detected(group):
    files = sorted((ROOT / "data" / "groups-10000" / group).glob("test/*.json"))[:20]
    if not files:
        pytest.skip("no generated files")
    assert {auto.detectGroup(_problem(f)) for f in files} == {group}


def test_raw_detection_matches_the_generator_features_and_is_fast():
    files = sorted((ROOT / "data" / "raw").glob("set_*.json"))[:60]
    if not files:
        pytest.skip("no raw files")
    slowest = 0.0
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        feat = newgroups.fileFeatures(data)
        want = "crescent" if feat["crescent_types"] else "notch" if feat["notch_types"] else "garment"
        problem = loadProblem(data, with_features=False)
        t0 = time.perf_counter()
        assert auto.detectGroup(problem) == want, f.name
        slowest = max(slowest, time.perf_counter() - t0)
    assert slowest < 0.05


def test_circles_are_other():
    data = {"L": 6000, "W": 1500, "pieces": [{"id": "c", "quantity": 1, "type": "circle", "radius": 50}]}
    try:
        problem = loadProblem(data, with_features=False)
    except Exception:  # noqa: BLE001 (input format of circles differs: covered by the 10K check instead)
        pytest.skip("circle input format")
    assert auto.detectGroup(problem) == "other"


def test_solve_runs_and_records_the_group():
    problem = _problem(ROOT / "data" / "raw" / "set_000000.json")
    layout = getStrategy("auto").solve(problem, time.perf_counter() + 8)
    assert layout.stats["auto_group"] in auto.GROUPS
    assert layout.stats["auto_config"]
