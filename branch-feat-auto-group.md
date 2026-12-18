# Branch feat/auto-group

Branched from `feat/groups-g25` at `e3befe37` (18/12/2026).

## What it does

- New strategy `auto` (`nesting_core/strategies/auto.py`, s001): reads the pieces of the input, decides its group by fixed
  geometry rules (no learning, no file names), then runs `strip` with that group's options from `configs/auto_params.json`.
  - crescent: a piece with 89 or 96 vertices and solidity 0.417 +- 0.005
  - notch: no crescent, a piece with 50-79 vertices and solidity 0.6-0.86
  - garment: every piece a polygon with <= 96 vertices
  - other: the rest (g25 options)
  The crescent / notch rules equal `tools/groups/newgroups.py` (a test keeps them equal).
- `configs/auto_config.json`: solve config that uses it (`python -m nesting_core solve <in> --config configs/auto_config.json`).
- crescent and notch use the garment options until their own tuning (plan 3.3 stage C) ends.

## Tested

- `uv run pytest` 190 passed, `uv run ruff check` clean (18/12).
- Detection on data: raw 1000 = crescent 312 / notch 361 / garment 327 (same as the generator's features); generated
  crescent 1000/1000, notch 600/600; detection <= 5 ms per file (mean 0.2 ms).
- 10K families (150 files each): garment, concave, long -> garment; max_polygon 39 notch / 111 other; the rest -> other.
- Not measured yet: n / S on raw with `auto` (needs a queue run).
