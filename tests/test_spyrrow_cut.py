"""Side build spyrrow_cut: it loads, and one set can be dropped from a solution."""

import pytest

from nesting_core.engine.spyrrow_cut import load
from nesting_core.strategies.strip import _dropOneSet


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
