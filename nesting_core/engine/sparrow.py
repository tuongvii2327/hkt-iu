"""Sparrow engine: strip packing of whole sets with sparrow (MIT, github.com/JeroenGar/sparrow).

Two ways to call it:
    packSets   through the `spyrrow` Python package (strategies strip, par_strip, rows, tile)
    _run       through the sparrow command line tool from env SPARROW_BIN, with warm start (strategy chain)

The code is moved here unchanged from strategies/strip.py and strategies/chain.py, which import it back.
"""

import json
import math
import subprocess
import tempfile
from pathlib import Path

from shapely import affinity
from shapely.geometry import Polygon

from ..checker import GAP
from ..constants import cpuCount

HALF_GAP_MM = GAP / 2 + 3e-4  # prebuffer: outlines grown by this, sparrow separation 0
SEPARATION_MM = GAP + 5e-4  # sparrow's minimum distance between items: a little more than the 1 mm gap
CIRCLE_SIDES = 64
WIDTH_PAD_MM = 5.0  # warm-start strip width above our own extent (sparrow may inflate outlines a little)


def _shape(piece):
    """Item outline around the reference point G (so a placement maps to Layout.add(theta, center))."""
    if piece.kind == "circle":
        r = piece.radius / math.cos(math.pi / CIRCLE_SIDES)  # polygon around the true circle
        return [
            (r * math.cos(2 * math.pi * k / CIRCLE_SIDES), r * math.sin(2 * math.pi * k / CIRCLE_SIDES))
            for k in range(CIRCLE_SIDES)
        ]
    return [(float(x), float(y)) for x, y in list(piece.poly.exterior.coords)[:-1]]


def wideCircle(piece, problem):
    """True for a disk whose polygon is taller than the fabric width: r close to W / 2 (tangent group: r = 750,
    W = 1500). The polygon around the circle is 2 * r / cos(pi / 64) = 1501.8 mm high, and sparrow also needs a few
    mm of room to find a first placement, so it can never place such an item.
    With wide_disks=True packSets lays these disks out itself."""
    return piece.kind == "circle" and 2 * piece.radius / math.cos(math.pi / CIRCLE_SIDES) + 6.0 > problem.W


def _wideUnits(problem, units):
    """Indexes of the units that are one wide disk (see wideCircle)."""
    return [
        k for k, (_, _, members) in enumerate(units) if len(members) == 1 and wideCircle(problem.types[members[0][0]], problem)
    ]


def makeUnits(problem, pairs=False, prebuffer=False):
    """Items given to sparrow, per set: [(outline, count per set, members)], members = [(type, d_theta, offset)].
    pairs=True: the pre-joined pairs of nesting_core.pairing (near-convex super pieces) become one item each;
    their outline is the pair's collision hull shrunk back by the offset distance (it still holds both pieces)."""
    units = []
    left = [t.quantity for t in problem.types]
    if pairs:
        from ..pairing import findPairs, planPairs
        from ..preprocess import OFFSET_DISTANCE

        chosen, left = planPairs(problem, findPairs(problem))
        counts = {}
        for pair in chosen:
            counts[id(pair)] = (pair, counts.get(id(pair), (pair, 0))[1] + 1)
        for pair, count in counts.values():
            outline = pair.hull.buffer(-OFFSET_DISTANCE, join_style="mitre")
            if outline.geom_type != "Polygon" or not outline.contains(pair.true_poly.buffer(-1e-6)):
                outline = pair.hull
            outline = outline.simplify(0.05)
            members = [(pair.type_a, 0.0, (0.0, 0.0)), (pair.type_b, pair.theta_b_deg, tuple(pair.offset_b))]
            units.append(([(float(x), float(y)) for x, y in list(outline.exterior.coords)[:-1]], count, members))
    for t, piece in enumerate(problem.types):
        if left[t]:
            units.append((_shape(piece), left[t], [(t, 0.0, (0.0, 0.0))]))
    if prebuffer:  # grow every outline by half the gap: then sparrow needs no separation at all
        from shapely.geometry import Polygon

        grown = []
        for outline, count, members in units:
            poly = Polygon(outline).buffer(HALF_GAP_MM, join_style="mitre", mitre_limit=2.0)
            grown.append(([(float(x), float(y)) for x, y in list(poly.exterior.coords)[:-1]], count, members))
        units = grown
    return units


def packSets(
    problem,
    n,
    seconds,
    seed=0,
    angles=None,
    workers=None,
    angle_step=None,
    transpose=False,
    early_stop=False,
    units=None,
    prebuffer=False,
    sparrow=None,
    wide_disks=False,
    initial=None,
    out=None,
    lib=None,
    target=None,
):
    """(strip length sparrow reached, poses [(type, 0, theta, center)]) for all pieces of n sets.
    wide_disks: lay out disks as wide as the fabric (wideCircle) in a row first (off = the plain behaviour).
    transpose: the strip is L high and grows along W; the layout is turned -90 deg back onto the fabric
    (a rotation, never a mirror). The returned length is then compared with W instead of L.
    initial: a spyrrow solution of the same instance (same n, units, settings) to start from; out: dict that gets
    the new spyrrow solution under "solution". lib: the spyrrow module to use (spyrrow_cut for the strip option cut).
    target: stop as soon as the length is at most this (spyrrow_cut cut3 and later only)."""
    if lib is None:
        import spyrrow
    else:
        spyrrow = lib

    units = units or makeUnits(problem)
    wide = _wideUnits(problem, units) if wide_disks and not transpose else []
    wide_poses, x0 = [], 0.0
    if wide:  # wide disks in a row from x = 0 (the fabric edge), centred in the width; the rest packs after them
        for k in wide:
            t = units[k][2][0][0]
            r = problem.types[t].radius
            for _ in range(units[k][1] * n):
                wide_poses.append((t, 0, 0.0, (x0 + r, problem.W / 2)))
                x0 += 2 * r + SEPARATION_MM
        if len(wide) == len(units):  # nothing else to pack: the row is the whole layout
            return x0 - SEPARATION_MM, wide_poses
    items = []
    tuned = dict(sparrow or {})
    small_step = tuned.pop("small_step", None)  # finer angles for the small pieces (area below small_frac of the largest)
    small_frac = float(tuned.pop("small_frac", 0.3))
    largest = max(Polygon(o).area for k, (o, _, _) in enumerate(units) if k not in wide)
    for k, (outline, count, _) in enumerate(units):
        if k in wide:
            continue
        step = angle_step
        if small_step and Polygon(outline).area < small_frac * largest:
            step = small_step
        if step:  # 0, step, 2 * step, ... (step divides 360)
            items.append(spyrrow.Item(str(k), outline, demand=count * n, allowed_orientations=None, rotation_step=float(step)))
        else:  # angles None = free rotation
            items.append(spyrrow.Item(str(k), outline, demand=count * n, allowed_orientations=angles))
    grow = 2 * HALF_GAP_MM if prebuffer else 0.0  # grown outlines may stick out of the fabric by half the gap
    instance = spyrrow.StripPackingInstance("sets", float(problem.L if transpose else problem.W) + grow, items)
    expl_frac = tuned.pop("expl_frac", None)
    if "nc_dist" in tuned or "nc_area" in tuned:  # close narrow concavities (sparrow CLI uses 0.01, 0.01)
        tuned["narrow_concavity_cutoff"] = (float(tuned.pop("nc_dist", 0.01)), float(tuned.pop("nc_area", 0.01)))
    if expl_frac:
        timing = {
            "total_computation_time": None,
            "exploration_time": max(int(seconds * expl_frac), 1),
            "compression_time": max(int(seconds * (1 - expl_frac)), 1),
        }
    else:
        timing = {"total_computation_time": max(int(seconds), 1)}
    config = spyrrow.StripPackingConfig(
        **timing,
        **tuned,
        min_items_separation=None if prebuffer else SEPARATION_MM,
        seed=seed,
        num_workers=workers or cpuCount(),
        early_termination=early_stop,  # False: sparrow uses all the seconds it gets
        **({"target_width": float(target) + grow} if target is not None else {}),
    )
    solution = None
    if initial is not None:  # warm start: go on from an earlier solution of the same instance (same n)
        try:
            solution = instance.solve(config, initial_solution=initial)
        except ValueError:
            solution = None
    if solution is None:
        solution = instance.solve(config)
    if out is not None:
        out["solution"] = solution  # kept for a warm start of the same n later
    poses = list(wide_poses)
    for item in solution.placed_items:
        theta = float(item.rotation)
        u, v = float(item.translation[0]) - grow / 2 + x0, float(item.translation[1]) - grow / 2
        if transpose:  # turn the whole strip by -90 deg: (u, v) -> (v, width - u)
            theta, (u, v) = theta - 90.0, (v, float(solution.width) - grow - u)
        c, s = math.cos(math.radians(theta)), math.sin(math.radians(theta))
        for t, d_theta, (dx, dy) in units[int(item.id)][2]:
            poses.append((t, 0, (theta + d_theta) % 360.0, (u + c * dx - s * dy, v + s * dx + c * dy)))
    return float(solution.width) - grow + x0, poses


def _instance(problem, units, n, angle_step):
    items = []
    for k, (outline, count, _) in enumerate(units):
        rotation = {"mode": "stepped", "step": float(angle_step)} if angle_step else {"mode": "continuous"}
        items.append(
            {
                "id": k,
                "orientation": {"rotation": rotation},
                "shape": {"type": "simple_polygon", "data": outline},
                "demand": count * n,
            }
        )
    return {"name": "sets", "min_item_separation": SEPARATION_MM, "items": items, "strip_height": float(problem.W)}


def _bounds(outline, rotation, translation):
    poly = affinity.rotate(Polygon(outline), rotation, origin=(0, 0))
    minx, miny, maxx, maxy = poly.bounds
    return minx + translation[0], miny + translation[1], maxx + translation[0], maxy + translation[1]


def _width(units, placed):
    return max(
        _bounds(units[p["item_id"]][0], p["transformation"]["rotation"], p["transformation"]["translation"])[2] for p in placed
    )


def _run(binary, instance, units, placed, seconds, seed):
    """Run the sparrow CLI (warm start when placed is given); returns (width, placed items of its result)."""
    with tempfile.TemporaryDirectory() as tmp:
        data = instance
        if placed is not None:
            data = dict(  # sparrow's ExtSPOutput: the instance fields flattened next to "solution"
                instance,
                solution={
                    "strip_width": _width(units, placed) + WIDTH_PAD_MM,
                    "layout": {"container_id": 0, "placed_items": placed, "density": 0.0},
                    "density": 0.0,
                    "run_time_sec": 0,
                },
            )
        path = Path(tmp) / "input.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        cmd = [binary, "-i", str(path), "-t", str(max(int(seconds), 1)), "-s", str(seed), "--workers", str(cpuCount())]
        done = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, timeout=seconds + 120)
        if done.returncode != 0:
            log = (
                (Path(tmp) / "output" / "log.txt").read_text(encoding="utf-8", errors="replace")
                if (Path(tmp) / "output" / "log.txt").exists()
                else ""
            )
            raise ValueError(f"sparrow exit {done.returncode}: {(done.stderr or '')[-600:]} {log[-600:]}")
        out = json.loads((Path(tmp) / "output" / "final_sets.json").read_text(encoding="utf-8"))
    sol = out["solution"]
    return float(sol["strip_width"]), sol["layout"]["placed_items"]
