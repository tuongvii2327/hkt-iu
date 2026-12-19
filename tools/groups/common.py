"""Shared pieces for the per-group g25 tuning: sample selection, one timed run, the CSV row.

A "config" here is {"id": str, "options": {...g25 overrides...}}. Every run uses strategy "strip" (g25's
own strategy); only the options differ. threads=2 by default (NESTING_CPUS), matching every machine in
the plan so results compare fairly across local / GCP / Kaggle / Actions / Codespaces.
"""

import csv
import json
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from nesting_core.checker import check
from nesting_core.engine import ENGINE_VERSION  # noqa: F401 (re-exported for run_group)
from nesting_core.preprocess import loadProblem
from nesting_core.strategies import getStrategy
from nesting_core.supervise import EXIT_MARGIN_S, SOFT_MARGIN_S, killTree

GROUPS_DIR = Path(__file__).resolve().parents[2] / "data" / "groups-10000"
STRATEGY = "strip"
STRATEGY_VERSION = getStrategy(STRATEGY).STRATEGY_VERSION
TIME_LIMIT_S = 110.0  # contest budget; checker + a bit of slack is left to the strategy itself (see strip.solve)

CSV_FIELDS = [
    "group", "tier", "config_id", "file",
    "n", "n_max", "area_ratio", "WA", "valid", "time_s",
    "threads", "host", "git_commit", "strategy", "strategy_version", "engine_version",
]


def groupDir(group):
    d = GROUPS_DIR / group
    if not d.is_dir():
        raise FileNotFoundError(f"no data/groups-10000/{group}; run tools/groups/<group>.py's own module or check the copy")
    return d


def loadIndex(group):
    """List of dict rows of data/groups-10000/<group>/index_<group>.csv (file path is relative to that folder)."""
    path = groupDir(group) / f"index_{group}.csv"
    with path.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def pickSample(rows, n, seed, exclude=frozenset(), levels=3):
    """n rows of `rows`, excluding ones whose "file" is in `exclude`, stratified into `levels` piece-count
    buckets so a small sample still spans small/medium/large sets. Deterministic for a given seed."""
    pool = [r for r in rows if r["file"] not in exclude]
    if not pool:
        return []
    pool = sorted(pool, key=lambda r: int(r["pieces"]))
    buckets = [pool[i::levels] for i in range(levels)]  # interleaved split keeps each bucket spread over the range
    rng = random.Random(seed)
    for b in buckets:
        rng.shuffle(b)
    out = []
    i = 0
    while len(out) < n and any(buckets):
        b = buckets[i % levels]
        if b:
            out.append(b.pop())
        i += 1
    return out[:n]


def writeFileList(rows, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(r["file"] for r in rows) + "\n", encoding="utf-8")


def readFileList(path):
    return [line.strip() for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def doneKeys(csv_path):
    """{(tier, config_id, file)} already in csv_path, so a re-run skips finished work."""
    if not Path(csv_path).exists():
        return set()
    with open(csv_path, encoding="utf-8") as fh:
        return {(r["tier"], r["config_id"], r["file"]) for r in csv.DictReader(fh)}


def gitCommit(root):
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "nesting_core", "tools", "pyproject.toml"],
            cwd=root, capture_output=True, text=True, check=True
        ).stdout.strip()
        return out + ("-dirty" if dirty else "")
    except Exception:  # noqa: BLE001 - commit info is reporting only, never fatal
        return "unknown"


# Group rules of strategy auto (branch feat/auto-group, nesting_core/strategies/auto.py) and of
# tools/groups/newgroups.py: crescent -> notch -> garment -> other. Kept equal (tests/test_auto_skip.py).
CRESCENT_VERTICES, CRESCENT_SOLIDITY, CRESCENT_TOL = (89, 96), 0.417, 0.005
NOTCH_VERTICES, NOTCH_SOLIDITY = (50, 79), (0.6, 0.86)
GARMENT_MAX_VERTICES = 96


def detectGroup(raw):
    """'crescent', 'notch', 'garment' or 'other' for one input JSON (fixed geometry rules, about 1 ms)."""
    from shapely.geometry import Polygon

    kinds = []
    for piece in raw["pieces"]:
        vertices = piece.get("vertices")
        if not vertices:
            kinds.append("circle")
            continue
        poly = Polygon(vertices)
        hull = poly.convex_hull.area
        solidity = poly.area / hull if hull > 0 else 1.0
        count = len(vertices)
        if count in CRESCENT_VERTICES and abs(solidity - CRESCENT_SOLIDITY) <= CRESCENT_TOL:
            kinds.append("crescent")
        elif NOTCH_VERTICES[0] <= count <= NOTCH_VERTICES[1] and NOTCH_SOLIDITY[0] <= solidity <= NOTCH_SOLIDITY[1]:
            kinds.append("notch")
        else:
            kinds.append("plain" if count <= GARMENT_MAX_VERTICES else "big")
    for group in ("crescent", "notch"):
        if group in kinds:
            return group
    return "garment" if all(k == "plain" for k in kinds) else "other"


def runOne(input_path, options, time_limit=TIME_LIMIT_S, threads=2, host=None):
    """Run g25 (strip + options) on one file under a hard wall-clock limit, in a child process (nesting_core.worker
    through supervise.runSupervised), so a hung attempt cannot block the whole batch. Returns a dict of the row's
    solver-specific fields (n, n_max, area_ratio, WA, valid, time_s)."""
    raw = json.loads(Path(input_path).read_text(encoding="utf-8"))
    n_max = loadProblem(json.loads(json.dumps(raw))).n_max
    options = dict(options)
    by_group = options.pop("by_group", None)  # {detected group: options}: the options of the file's group
    only = options.pop("only_groups", None)  # run only on files of these detected groups; the others get n = 0
    if by_group is not None:
        group = detectGroup(raw)
        if group in by_group:
            options = dict(by_group[group])
        elif "default" in by_group:
            options = dict(by_group["default"])
        else:
            only = []  # no options for this group: skipped like only_groups (n = 0, time 0)
    if only is not None and detectGroup(raw) not in only:
        report = check(raw, {"placements": []})
        return {"strategy": STRATEGY, "strategy_version": STRATEGY_VERSION,
                "n": 0, "n_max": n_max, "area_ratio": 0.0, "WA": float(report["WA"]), "valid": report["valid"],
                "time_s": 0.0, "threads": threads, "host": host or platform.node()}
    fallback = options.pop("worker_fallback", True)  # False: skip the worker's greedy B fallback (see nesting_core.worker)
    strategy = options.pop("strategy", STRATEGY)
    # strategy deadline (s) below the hard kill at time_limit: measures how far a strategy overruns
    soft_limit = options.pop("soft_limit", None)  # another strategy than strip (baselines: greedy_b, portfolio, best_of)
    config = {"strategy": strategy, "options": options, "time_limit": time_limit, "fallback": fallback}

    env = dict(os.environ)
    env["NESTING_CPUS"] = str(threads)
    t0 = time.time()
    folder = Path(tempfile.mkdtemp(prefix="g25_group_"))
    try:
        config_path = folder / "config.json"
        best_path = folder / "best.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        hard_end = t0 + time_limit - EXIT_MARGIN_S
        soft_end = hard_end - SOFT_MARGIN_S
        if soft_limit is not None:
            soft_end = min(soft_end, t0 + float(soft_limit) - EXIT_MARGIN_S - SOFT_MARGIN_S)
        cmd = [sys.executable, "-m", "nesting_core.worker", str(Path(input_path).resolve()), str(config_path),
               str(best_path), repr(soft_end)]
        extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        root = Path(__file__).resolve().parents[2]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=root, env=env, **extra)
        killed = False
        try:
            proc.wait(timeout=max(0.0, hard_end - time.time()))
        except subprocess.TimeoutExpired:
            killed = True
        finally:
            if killed or proc.poll() is None:
                killTree(proc)
        if best_path.exists():
            saved = json.loads(best_path.read_text(encoding="utf-8"))
            solution, report = saved["solution"], saved["report"]
        else:
            solution = {"placements": []}
            report = check(raw, solution)
        elapsed = time.time() - t0
    finally:
        shutil.rmtree(folder, ignore_errors=True)

    fabric_area = float(raw["L"]) * float(raw["W"])
    area_ratio = 1.0 - float(report["WA"]) / fabric_area if fabric_area else 0.0
    return {
        "strategy": strategy,
        "strategy_version": getStrategy(strategy).STRATEGY_VERSION,
        "n": report["n"],
        "n_max": n_max,
        "area_ratio": area_ratio,
        "WA": float(report["WA"]),
        "valid": report["valid"],
        "time_s": round(elapsed, 2),
        "threads": threads,
        "host": host or platform.node(),
    }


def appendRow(csv_path, row):
    """Append one row, creating the file with a header if it does not exist yet. One test = one line = one write,
    so a killed machine loses at most the test in flight."""
    path = Path(csv_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        if is_new:
            w.writeheader()
        w.writerow(row)
        fh.flush()
        os.fsync(fh.fileno())
