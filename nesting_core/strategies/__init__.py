"""Strategies: plans that fill the fabric with whole sets by calling the engine (brief 04).

Each module has STRATEGY_NAME, STRATEGY_VERSION and solve(problem, deadline, **options) -> Layout.
"""

import importlib

STRATEGY_MODULES = {
    "greedy_b": "greedy_b",
    "tiling_a": "tiling_a",
    "hybrid": "hybrid",
    "portfolio": "portfolio",
    "best_of": "best_of",
    "strip": "strip",
    "par_strip": "par_strip",
    "chain": "chain",
    "split": "split",
    "tile": "tile",
    "rows": "rows",
    "layered": "layered",
    "auto": "auto",
}


def getStrategy(name):
    """Module of a strategy by name."""
    if name not in STRATEGY_MODULES:
        raise KeyError(f"unknown strategy {name!r}; known: {sorted(STRATEGY_MODULES)}")
    return importlib.import_module(f"{__name__}.{STRATEGY_MODULES[name]}")
