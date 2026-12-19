"""Strip packing of all pieces of n sets at once (sparrow, via the MIT-licensed `spyrrow` package).

Key point of the problem: a set is only a COUNT of pieces per type (same set_id), its pieces do not have to sit
together. So "n sets fit" is the same as "n * quantity copies of every type fit in L x W". This strategy asks
sparrow (overlap minimisation + guided local search, state of the art for strip packing) for the shortest strip
of height W that holds every piece of n sets, with any rotation and >= 1 mm between pieces; n sets fit when
that length is <= L. It starts from the n of a short greedy B run and tries n + 1, n + 2, ... while time is left.

Options:
    b_frac       share of the time for the greedy B start (also the fallback result)
    start_ratio  first guess n = start_ratio * n_max; then n moves by n * L / length reached
    tries        attempts that share the time; the last one gets all the time left, and a failed n
                 that is still the next one is tried again with a new seed
    angles       None = free rotation; or a list of allowed angles in degrees
    angle_step   e.g. 90 -> angles 0, 90, 180, 270 (overrides angles)
    fill_frac    share of the time for filling the holes with one more set (our NFP engine, many angles;
                 default 0: on hard9 it never added a set and ran past the deadline)
    prebuffer    grow outlines by half the gap and let sparrow pack with no separation (pieces may touch
                 the fabric edge)
    pairs        pre-join pieces into near-convex pairs (nesting_core.pairing) and pack the pairs as items
    early_stop   let sparrow stop before its time is up (default False: use all of it)
    tile_frac    share of the time for a tile start (strategy tile, blocks tile_ks); 0 = off
    greedy_start False: no greedy B start (start from nothing). The greedy start computes NFPs that cannot stop
                 at a deadline, so on pieces with 100+ vertices (irregular group) it can run past the whole time
                 limit and the test ends with n = 0. Default True (old behaviour).
    wide_disks   disks as wide as the fabric (r ~ W / 2, tangent group) go in a row first; sparrow cannot place them
    transpose    pack along the 1500 mm side (strip L high) instead of along the 6000 mm side
    seed         first sparrow seed
    search       "ratio" (default): next n ~ n * L / length reached; "bisect": binary search on n between
                 floor(start_ratio * n_max) - 1 (taken as fitting) and n_max, middle rounded down; when the range is
                 one wide the failed n is tried again with all the time left
    cut          side build spyrrow_cut (vendor/spyrrow_cut): pack floor(cut_ratio * n_max) sets with cut_first of the
                 time; while the strip is longer than the fabric, remove the pieces of one set from the solution and
                 let sparrow go on from what is left (warm start with one set less), half the time left each step.
                 cut_mode "mark": the removed set is the last copies of every item; "right": the right-most copies
                 cut_drop "one" (default): one set per step as above; "area": one pack of cut_first of the time, then
                 R = overlap (sum of areas - area of their union) + piece area outside the fabric, drop ceil(R / set
                 area) sets at once, and pack again from what is left with all the time left (whole sets inside kept)
    fast         sparrow from the side build spyrrow_cut (link-time optimized; x86-64-v3 wheel on AVX2 CPUs): the same
                 search as spyrrow, about 1.5-2x more work in the same time
    hold         a failed n whose strip is at most hold * L too long is tried again (warm) instead of n - 1 first;
                 the pieces inside the fabric still give whole sets meanwhile (0 = off)
    climb        one path up instead of equal shares (needs fast, cut3 build): every pack stops as soon as it fits
                 L; the next n = n + 1 starts from that layout plus one set in columns right of it and gets all the
                 time left; a failed n drops one set (right-most pieces) and tries n - 1 with climb_first of the time
    climb_first  share of the time left for the first pack and for each step down (default 0.4)
    warm         a failed n that is tried again goes on from its last sparrow solution (spyrrow initial_solution)
                 instead of starting from scratch with a new seed
    sp_small_step / sp_small_frac: rotation step for pieces smaller than small_frac x the largest one
    sp_<name>    any StripPackingConfig field (sp_iter_no_imprv_limit=400, sp_poly_simpl_tolerance=0, ...);
                 sp_nc_dist / sp_nc_area: narrow concavity closing; sp_expl_frac: exploration share of the time
"""

import math
import threading
import time

from .. import progress
from ..checker import check
from ..engine import Layout
from ..engine.sparrow import CIRCLE_SIDES, HALF_GAP_MM, SEPARATION_MM, _shape, makeUnits, packSets  # noqa: F401
from ..output import _formatNumbers
from .common import setCount
from .portfolio import _rawJson, layoutFromPoses

STRATEGY_NAME = "strip"
STRATEGY_VERSION = "014"  # bump when the results of this strategy change

MIN_TRY_S = 5
B_MAX_S = 60.0  # greedy B start: at most this long
BIG_ITEMS = 6000  # n_max * pieces per set above this: one sparrow pack may overrun the whole run
BIG_B_FRAC = 0.25  # greedy start share on such files (stage 8: gen_pants_00024 fell to 44 sets)


def truncate(problem, poses):
    """Keep only the pieces that lie inside the fabric and regroup them into whole sets: a set is just a count
    of pieces per type, so any piece of type t can go to any set. Returns (poses of whole sets, sets)."""
    layout = layoutFromPoses(problem, [(t, 0, th, c) for t, _, th, c in poses])
    inside = [[] for _ in problem.types]
    for pose, placed in zip(poses, layout.placed, strict=True):
        minx, miny, maxx, maxy = placed.true_poly.bounds
        if maxx <= problem.L + 1e-7 and maxy <= problem.W + 1e-7 and minx >= -1e-7 and miny >= -1e-7:
            inside[pose[0]].append(pose)
    sets = min(len(inside[t]) // q.quantity for t, q in enumerate(problem.types))
    out = []
    for t, q in enumerate(problem.types):
        for k, (_, _, th, c) in enumerate(inside[t][: sets * q.quantity]):
            out.append((t, k // q.quantity, th, c))
    return out, sets


def _fillHoles(problem, layout, n, deadline, raw):
    """Our NFP engine tries to put whole extra sets into the holes left by sparrow (pieces anywhere, many
    angles). Kept only when the checker agrees. Returns (layout, sets)."""
    from .greedy_b import gapFill

    poses = [(p.type_index, p.set_id, p.theta_deg, p.center) for p in layout.placed]
    added = gapFill(layout, deadline)
    print(f"strip: hole filling added {added} set(s)", flush=True)
    if added:
        ok, got = _valid(problem, layout, raw)
        if ok and got > n:
            return layout, got
        return layoutFromPoses(problem, poses), n  # the filled layout failed the checker: back to the packed one
    return layout, n


def _valid(problem, layout, raw):
    report = check(raw, {"placements": _formatNumbers(layout.toPlacements())})
    if report["valid"]:
        layout.stats["check_report"] = report  # solve.py reuses it instead of checking the same layout again
        progress.report(layout, report)  # a run stopped by the time limit keeps this layout
    return report["valid"], report["n"]


CHECK_S_PER_PIECE = 0.004  # first guess of the checker time per placed piece (gen files: 5-8 s for ~2000 pieces)
POST_FIXED_S = 2.0  # truncate + rebuilding the layout, besides the checker
SPARROW_OVER_S = 1.0  # sparrow runs past the seconds it is given by about this
OVER_SAFETY = 0.6  # share of the expected overrun kept free; the hard limit (_packWithin) covers the rest
SPARROW_OVER_PER_ITEM_S = 0.0025  # ... plus this per piece to pack (gen files: 2-5 ms per piece; adapts)


def _packWithin(args, kwargs, hard_end):
    """packSets in a daemon thread (spyrrow releases the GIL); None when it is not done by hard_end."""
    out = {}

    def run():
        try:
            out["result"] = packSets(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 (raised again in the caller's thread)
            out["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(max(0.0, hard_end - time.perf_counter()))
    if worker.is_alive():
        return None
    if "error" in out:
        raise out["error"]
    return out["result"]


def _dropOneSet(lib, solution, units, mode):
    """The spyrrow_cut solution without the pieces of one set: per item, drop its `count per set` copies
    (mode "mark": the last ones listed, "right": the right-most ones)."""
    by_id = {}
    for k, item in enumerate(solution.placed_items):
        by_id.setdefault(item.id, []).append(k)
    drop = set()
    for uid, idxs in by_id.items():
        count = units[int(uid)][1]
        if mode == "right":
            idxs = sorted(idxs, key=lambda k: solution.placed_items[k].translation[0])
        drop.update(idxs[-count:])
    kept = [
        lib.PlacedItem(p.id, tuple(p.translation), p.rotation, p.reflected)
        for k, p in enumerate(solution.placed_items)
        if k not in drop
    ]
    return lib.StripPackingSolution(solution.width, kept)


def _addOneSet(lib, solution, units, height, angle_step, angles, gap=1.2):
    """The spyrrow_cut solution plus the pieces of one more set, in columns right of it (a feasible start for
    n + 1), or None when a piece is taller than the strip in every allowed angle we try."""
    if angles:
        choices = [float(a) for a in angles]
    elif angle_step and 90 % angle_step:
        choices = [0.0]
    else:
        choices = [0.0, 90.0]
    placed = [lib.PlacedItem(p.id, tuple(p.translation), p.rotation, p.reflected) for p in solution.placed_items]
    x0, col_w, y = float(solution.width) + gap, 0.0, 0.0
    for k, (outline, count, _) in enumerate(units):
        best = None
        for a in choices:
            c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
            pts = [(c * x - s * y_, s * x + c * y_) for x, y_ in outline]
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            w, h = max(xs) - min(xs), max(ys) - min(ys)
            if h <= height - 2 * gap and (best is None or w < best[1]):
                best = (a, w, h, min(xs), min(ys))
        if best is None:
            return None
        a, w, h, min_x, min_y = best
        for _ in range(count):
            if y + h > height - gap:  # next column
                x0, col_w, y = x0 + col_w + gap, 0.0, 0.0
            placed.append(lib.PlacedItem(str(k), (x0 - min_x, y + gap / 2 - min_y), a, False))
            y += h + gap
            col_w = max(col_w, w)
    return lib.StripPackingSolution(x0 + col_w + gap, placed)


def overflowArea(problem, poses):
    """R of cut_drop "area": overlap (sum of piece areas - area of their union, so k pieces on one spot count k - 1
    times) + the area of every piece that lies outside the fabric."""
    from shapely import box, unary_union

    layout = layoutFromPoses(problem, [(t, 0, th, c) for t, _, th, c in poses])
    polys = [p.true_poly for p in layout.placed]
    fabric = box(0, 0, problem.L, problem.W)
    outside = sum(p.area - p.intersection(fabric).area for p in polys)
    overlap = sum(p.area for p in polys) - unary_union(polys).area if polys else 0.0
    return max(overlap, 0.0) + outside


def _cutSearch(problem, raw, units, pack_deadline, best, best_n, set_pieces, check_rate, over_rate, pack_kw,
               cut_ratio, cut_first, cut_mode, limit, cut_drop="one"):
    """Option cut (see the module doc). Returns (best layout, sets)."""
    from ..engine.spyrrow_cut import load

    lib = load()
    n = max(best_n + 1, math.floor(cut_ratio * problem.n_max))
    initial, first, first_done = None, True, False
    while n > best_n:
        post_s = POST_FIXED_S + 1.25 * check_rate * n * set_pieces
        left = pack_deadline - time.perf_counter() - post_s
        items = n * set_pieces
        over_s = OVER_SAFETY * (SPARROW_OVER_S + over_rate * items)
        later = left if cut_drop == "area" else left / 2
        seconds = (left * cut_first if first else later) - over_s
        if seconds < MIN_TRY_S:
            seconds = left - over_s
        if seconds < MIN_TRY_S:
            break
        first = False
        out = {}
        kw = dict(pack_kw)
        seed = kw.pop("seed")
        angles = kw.pop("angles")
        t_pack = time.perf_counter()
        got_pack = _packWithin(
            (problem, n, seconds, seed, angles), dict(kw, units=units, initial=initial, out=out, lib=lib), pack_deadline - post_s
        )
        if got_pack is None:
            print(f"strip: cut n={n} abandoned at the hard time limit", flush=True)
            break
        length, poses = got_pack
        over_rate = max(over_rate, (time.perf_counter() - t_pack - seconds - SPARROW_OVER_S) / items)
        print(f"strip: cut n={n} length={length:.1f} (limit {limit}) warm={initial is not None} in {seconds:.0f} s", flush=True)
        kept, sets = truncate(problem, poses)
        if sets > best_n:
            layout = layoutFromPoses(problem, kept)
            t_check = time.perf_counter()
            ok, got = _valid(problem, layout, raw)
            check_rate = max(check_rate, (time.perf_counter() - t_check) / max(len(layout.placed), 1))
            if ok and got > best_n:
                best, best_n = layout, got
        if length <= limit or "solution" not in out:
            break
        if cut_drop == "area":
            if not first_done:
                drops = min(max(1, math.ceil(overflowArea(problem, poses) / problem.A_set)), n - best_n - 1)
                if drops < 1:
                    break
                print(f"strip: cut area drops {drops} set(s)", flush=True)
                solution = out["solution"]
                for _ in range(drops):
                    solution = _dropOneSet(lib, solution, units, cut_mode)
                initial, n, first_done = solution, n - drops, True
                continue
            break
        initial = _dropOneSet(lib, out["solution"], units, cut_mode)
        n -= 1
    return best, best_n


def solve(
    problem,
    deadline,
    b_frac=0.05,
    start_ratio=0.8,
    tries=4,
    angles=None,
    angle_step=None,
    transpose=False,
    early_stop=False,
    fill_frac=0.0,
    pairs=False,
    prebuffer=False,
    seed=0,
    tile_frac=0.0,
    tile_ks="4;6;8",
    wide_disks=False,
    greedy_start=True,
    search="ratio",
    warm=False,
    cut=False,
    cut_ratio=0.9,
    cut_first=0.6,
    cut_mode="mark",
    cut_drop="one",
    fast=False,
    hold=0.0,
    climb=False,
    climb_first=0.4,
    **sparrow_kw,
):
    """Guess n, pack, and move n by what the strip length says: n_next ~ n * L / length.
    Each attempt gets an equal share of the time left over the attempts left."""
    from . import getStrategy

    t0 = time.perf_counter()
    raw = _rawJson(problem)
    units = makeUnits(problem, pairs, prebuffer)
    fill_s = fill_frac * (deadline - t0)  # kept for the final "one more set in the holes" step
    pack_deadline = deadline - fill_s
    if problem.n_max * sum(t.quantity for t in problem.types) > BIG_ITEMS:  # sparrow may not finish one pack:
        b_frac = max(b_frac, BIG_B_FRAC)  # give the greedy start (kept when every pack fails) more time
    if greedy_start:
        best = getStrategy("greedy_b").solve(problem, t0 + min(b_frac * (deadline - t0), B_MAX_S))
    else:
        best = Layout(problem)  # empty start: n grows from the first sparrow pack
    best_n = setCount(best)
    if tile_frac > 0:  # tile start: blocks of k sets repeated along L win on files with many sets
        tiled = getStrategy("tile").solve(problem, t0 + tile_frac * (deadline - t0), ks=tile_ks, angle_step=angle_step or 90)
        if setCount(tiled) > best_n and _valid(problem, tiled, raw)[0]:
            best, best_n = tiled, setCount(tiled)
    start_n = best_n
    set_pieces = sum(t.quantity for t in problem.types)
    check_rate = CHECK_S_PER_PIECE
    over_rate = SPARROW_OVER_PER_ITEM_S  # largest sparrow overrun per piece seen so far
    if best.placed:  # measure the checker on the start layout: time after each pack must cover it
        t_check = time.perf_counter()
        _valid(problem, best, raw)
        check_rate = max((time.perf_counter() - t_check) / len(best.placed), 1e-4)
    limit = problem.W if transpose else problem.L
    fast_lib = None
    if fast:
        from ..engine.spyrrow_cut import load

        fast_lib = load()
    if cut:
        sparrow = {key[3:]: v for key, v in sparrow_kw.items() if key.startswith("sp_")}
        best, best_n = _cutSearch(
            problem, raw, units, pack_deadline, best, best_n, set_pieces, check_rate, over_rate,
            dict(angles=angles, angle_step=angle_step, transpose=transpose, early_stop=early_stop, prebuffer=prebuffer,
                 wide_disks=wide_disks, sparrow=sparrow, seed=seed),
            cut_ratio, cut_first, cut_mode, limit, cut_drop,
        )
        best.stats.update(strip_start_n=start_n, strip_n=best_n, fill_n=best_n)
        return best
    failed = problem.n_max + 1  # smallest n that did not fit yet
    guess = math.floor(start_ratio * problem.n_max)
    n = max(best_n + 1, guess)
    lo = max(best_n, guess - 1)  # bisect: lo is taken as fitting, failed does not fit
    solutions = {}  # warm: n -> last spyrrow solution
    if climb:  # climb keeps every solution: it starts n + 1 / n - 1 from them
        if fast_lib is None:
            raise ValueError("strip climb needs fast=True (spyrrow_cut with target_width)")
        warm = True
    fit_n, up = None, False  # climb: largest n whose pack fitted; up = this pack is the step n + 1 after a fit
    strip_h = float(problem.L if transpose else problem.W) + (2 * HALF_GAP_MM if prebuffer else 0.0)
    k = 0
    while best_n < problem.n_max:
        if search == "bisect":
            if failed - lo <= 1 and best_n < lo:  # the assumed lower end never fitted: search below it
                lo = best_n
            n = (lo + failed) // 2 if failed - lo > 1 else failed
            n = max(min(n, problem.n_max), best_n + 1)
        else:
            # the next n: never below best + 1; a failed n is tried again (new seed, more time) when it is the next one
            n = max(min(n, failed - 1), best_n + 1)
        post_s = POST_FIXED_S + 1.25 * check_rate * n * set_pieces  # truncate + checker after this pack
        left = pack_deadline - time.perf_counter() - post_s
        if left < MIN_TRY_S:
            break
        if search == "bisect":  # one share per probe still needed; the last probe gets all the time left
            probes = max(1, math.ceil(math.log2(failed - lo))) if failed - lo > 1 else 1
            share = left if probes == 1 else max(MIN_TRY_S, left / probes)
        elif climb:
            share = left if up else max(MIN_TRY_S, left * climb_first)
        else:
            share = left if k >= tries - 1 else max(MIN_TRY_S, left / (tries - k))
        items = n * set_pieces
        over_s = OVER_SAFETY * (SPARROW_OVER_S + over_rate * items)  # sparrow overruns: ask for less
        seconds = share - over_s
        if seconds < MIN_TRY_S and k < tries - 1 and not climb:  # too little for several tries: this one is the last
            k = tries - 1
            seconds = left - over_s
        if seconds < MIN_TRY_S:
            break
        initial = solutions.get(n) if warm else None
        if climb and initial is None:
            if up and fit_n in solutions:
                initial = _addOneSet(fast_lib, solutions[fit_n], units, strip_h, angle_step, angles)
            elif n + 1 in solutions:
                initial = _dropOneSet(fast_lib, solutions[n + 1], units, "right")
        t_pack = time.perf_counter()
        args = (problem, n, seconds, seed + k, angles)
        kwargs = dict(
            angle_step=angle_step,
            transpose=transpose,
            early_stop=early_stop,
            units=units,
            prebuffer=prebuffer,
            wide_disks=wide_disks,
            sparrow={key[3:]: v for key, v in sparrow_kw.items() if key.startswith("sp_")},
            initial=initial,
            lib=fast_lib,
            out={} if warm else None,
            **({"target": limit} if climb else {}),
        )
        warm_out = kwargs["out"]
        got_pack = _packWithin(args, kwargs, pack_deadline - post_s)
        if got_pack is None:  # sparrow ran past the hard limit: keep the best so far (its thread dies with the process)
            print(f"strip: n={n} abandoned at the hard time limit", flush=True)
            break
        length, poses = got_pack
        over_rate = max(over_rate, (time.perf_counter() - t_pack - seconds - SPARROW_OVER_S) / items)
        k += 1
        print(f"strip: n={n} length={length:.1f} (limit {limit}) in {seconds:.0f} s", flush=True)
        kept, sets = truncate(problem, poses)  # also a failed attempt gives whole sets
        if sets > best_n:
            layout = layoutFromPoses(problem, kept)
            t_check = time.perf_counter()
            ok, got = _valid(problem, layout, raw)
            check_rate = max(check_rate, (time.perf_counter() - t_check) / max(len(layout.placed), 1))
            if ok and got > best_n:
                best, best_n = layout, got
        if warm_out is not None and "solution" in warm_out:
            solutions[n] = warm_out["solution"]
        if climb:
            if length <= limit:
                fit_n, up, n = n, True, n + 1
            else:
                failed, up = n, False
                n = n - 1 if fit_n is None else fit_n + 1  # after a fit the same n + 1 again goes on from its solution
                if fit_n is not None and n >= failed:
                    up = True
        elif length <= limit:
            lo = max(lo, n)
            n = max(best_n + 1, math.floor(n * limit / length))
        elif warm and length <= limit * (1 + hold):
            pass  # close: go on compressing the same n from its solution
        else:
            failed = n
            n = math.floor(n * limit / length)
    best = best if best is not None else Layout(problem)
    packed_n = best_n
    if fill_s > 1 and best_n < problem.n_max:
        best, best_n = _fillHoles(problem, best, best_n, deadline - 1.0, raw)
    best.stats.update(strip_start_n=start_n, strip_n=packed_n, fill_n=best_n)
    return best
