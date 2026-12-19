"""Side build spyrrow_cut: it loads, and one set can be dropped from a solution."""

import pytest

from nesting_core.engine.spyrrow_cut import load
from nesting_core.strategies.strip import _addOneSet, _dropOneSet


def _lib():
    try:
        return load()
    except RuntimeError as exc:  # no wheel for this machine
        pytest.skip(str(exc))


def test_drop_one_set_mark_and_right():
    lib = _lib()
    placed = [lib.PlacedItem("0", (x, 0.0), 0.0) for x in (5.0, 1.0, 3.0)] + [lib.PlacedItem("1", (2.0, 0.0), 90.0)]
    solution = lib.StripPackingSolution(10.0, placed)
    units = [(None, 1, None), (None, 1, None)]  # one copy of each item per set
    marked = _dropOneSet(lib, solution, units, "mark")
    assert sorted(p.translation[0] for p in marked.placed_items if p.id == "0") == [1.0, 5.0]
    assert not [p for p in marked.placed_items if p.id == "1"]
    right = _dropOneSet(lib, solution, units, "right")
    assert sorted(p.translation[0] for p in right.placed_items if p.id == "0") == [1.0, 3.0]
    assert right.width == 10.0


def test_overflow_area_counts_outside_and_overlap():
    from types import SimpleNamespace

    from shapely.geometry import box

    from nesting_core.strategies import strip

    class FakeLayout:
        def __init__(self, polys):
            self.placed = [SimpleNamespace(true_poly=p) for p in polys]

    polys = [box(0, 0, 10, 10), box(5, 0, 15, 10), box(5, 0, 15, 10), box(95, 0, 105, 10)]
    orig = strip.layoutFromPoses
    strip.layoutFromPoses = lambda problem, poses: FakeLayout(polys)
    try:
        got = strip.overflowArea(SimpleNamespace(L=100, W=50), [(0, 0, 0, (0, 0))] * 4)
    finally:
        strip.layoutFromPoses = orig
    # overlap: 50 (two) + 100 (three on one spot -> twice the 50 shared, plus the full copy) = sum - union
    assert abs(got - (400 - 250 + 50)) < 1e-6


def test_fast_build_packs_like_spyrrow():
    """The same instance, seed and evaluation budget give the same strip with spyrrow and the side build."""
    import spyrrow

    lib = _lib()
    widths = []
    for mod in (spyrrow, lib):
        items = [mod.Item("0", [(0, 0), (40, 0), (40, 20), (0, 20)], demand=6, allowed_orientations=[0.0, 90.0])]
        inst = mod.StripPackingInstance("t", 50.0, items)
        cfg = mod.StripPackingConfig(total_computation_time=None, exploration_time=20, compression_time=5, seed=1,
                                     num_workers=1, max_evaluations=2000, early_termination=False)
        widths.append(inst.solve(cfg).width)
    assert abs(widths[0] - widths[1]) < 1e-3


def test_cpu_level_is_a_bool(monkeypatch):
    from nesting_core.engine import spyrrow_cut

    assert spyrrow_cut.cpuIsV3() in (True, False)
    monkeypatch.setenv("NESTING_SPARROW_GENERIC", "1")
    assert spyrrow_cut.cpuIsV3() is False


def test_target_width_stops_early():
    """With a target the run ends as soon as a feasible strip is that narrow, long before its time limit."""
    import time

    lib = _lib()
    items = [lib.Item("0", [(0, 0), (40, 0), (40, 20), (0, 20)], demand=6, allowed_orientations=[0.0, 90.0])]
    inst = lib.StripPackingInstance("t", 50.0, items)
    cfg = lib.StripPackingConfig(total_computation_time=None, exploration_time=30, compression_time=5, seed=1,
                                 num_workers=1, early_termination=False, target_width=200.0)
    t0 = time.perf_counter()
    sol = inst.solve(cfg)
    assert sol.width <= 200.0
    assert time.perf_counter() - t0 < 10


def test_add_one_set_is_a_feasible_start():
    """A fitted solution plus one set in columns right of it is accepted as the start of n + 1."""
    lib = _lib()
    outline = [(0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)]
    units = [(outline, 2, [])]

    def instance(n):
        return lib.StripPackingInstance("t", 50.0, [lib.Item("0", outline, demand=2 * n, allowed_orientations=[0.0, 90.0])])

    cfg = lib.StripPackingConfig(total_computation_time=None, exploration_time=2, compression_time=1, seed=1,
                                 num_workers=1, early_termination=True)
    sol = instance(2).solve(cfg)
    start = _addOneSet(lib, sol, units, 50.0, None, [0.0, 90.0])
    assert len(start.placed_items) == 6 and start.width > sol.width
    assert len(instance(3).solve(cfg, initial_solution=start).placed_items) == 6
