"""Strategy auto: read the pieces of the input, decide its instance group by fixed geometry rules (no learning,
no file names), then run strip with the options tuned for that group (configs/auto_params.json).

Groups (rules in `detectGroup`, checked in this order):
    crescent  at least one piece is a crescent: 89 or 96 vertices, solidity (area / convex hull area) 0.417 +- 0.005
    notch     no crescent, at least one mildly notched piece: 50-79 vertices, solidity 0.6-0.86
    garment   every piece a polygon with at most 96 vertices (the garment family of the generator)
    other     anything else (circles, very large polygons, ...): the default options (g25)

The crescent / notch rules are the ones of tools/groups/newgroups.py (kept equal: see tests/test_auto.py).
Cost: one convex hull per piece type (at most 30), about a millisecond per file.
"""

import json
import time
from pathlib import Path

from . import getStrategy

STRATEGY_NAME = "auto"
STRATEGY_VERSION = "001"  # bump when the results of this strategy change

PARAMS_PATH = Path(__file__).resolve().parents[2] / "configs" / "auto_params.json"
CRESCENT_VERTICES = (89, 96)
CRESCENT_SOLIDITY = 0.417
CRESCENT_TOL = 0.005
NOTCH_VERTICES = (50, 79)
NOTCH_SOLIDITY = (0.6, 0.86)
GARMENT_MAX_VERTICES = 96
GROUPS = ("crescent", "notch", "garment", "other")


def pieceKind(piece):
    """'circle', 'crescent', 'notch' or 'plain' for one piece type of a loaded problem."""
    if piece.kind == "circle":
        return "circle"
    vertices = len(piece.original)
    hull_area = piece.poly.convex_hull.area
    solidity = piece.poly.area / hull_area if hull_area > 0 else 1.0
    if vertices in CRESCENT_VERTICES and abs(solidity - CRESCENT_SOLIDITY) <= CRESCENT_TOL:
        return "crescent"
    if NOTCH_VERTICES[0] <= vertices <= NOTCH_VERTICES[1] and NOTCH_SOLIDITY[0] <= solidity <= NOTCH_SOLIDITY[1]:
        return "notch"
    return "plain"


def detectGroup(problem):
    """Group of a loaded problem (see the module docstring)."""
    kinds = [pieceKind(t) for t in problem.types]
    if "crescent" in kinds:
        return "crescent"
    if "notch" in kinds:
        return "notch"
    if "circle" not in kinds and all(len(t.original) <= GARMENT_MAX_VERTICES for t in problem.types):
        return "garment"
    return "other"


def loadParams(path=PARAMS_PATH):
    """{group: {"id": ..., "options": {...}}} for every group of GROUPS."""
    params = json.loads(Path(path).read_text(encoding="utf-8"))["groups"]
    missing = [g for g in GROUPS if g not in params]
    if missing:
        raise ValueError(f"{path}: no options for groups {missing}")
    return params


def solve(problem, deadline, params_path=None):
    """Detect the group, then run strip with that group's options."""
    t0 = time.perf_counter()
    group = detectGroup(problem)
    chosen = loadParams(params_path or PARAMS_PATH)[group]
    print(f"auto: group {group} -> {chosen['id']} ({(time.perf_counter() - t0) * 1000:.1f} ms)", flush=True)
    layout = getStrategy("strip").solve(problem, deadline, **chosen["options"])
    layout.stats.update(auto_group=group, auto_config=chosen["id"])
    return layout
