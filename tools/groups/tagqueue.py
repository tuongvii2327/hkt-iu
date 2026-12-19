"""Shared work queue on git tags for the plan v2 search: every platform takes work from one queue.

Unit = one file of one tier of one group, run with every config of that tier on one slot, so all configs of a file
run on the same machine (paired comparisons stay clean). The queue lives in the GitHub repo as tags that point to
small blobs (JSON). Tags are created with plain `git push`, which refuses a tag that already exists, so a tag is a
lock; they are read with `git ls-remote` / `git fetch` (no REST API, no API rate limit):
    <P>/<group>/<tier>/c/<file stem>/a<k>               claim, attempt k (blob: host, slot, time)
    <P>/<group>/<tier>/d/<file stem>                    result (blob: {"host", "rows": [CSV rows]})
    <P>/<group>/<tier>/p                                configs of the tier (every tier after the first)
    <P>/_m/<host>                                       heartbeat of a machine, moved (force push) every 5 min
                                                        (blob: platform, home, slots, files running now, time)
<P> = env G25_QUEUE_PREFIX (default "gq"). The configs of a tier are picked by the first machine that sees the
previous tier complete, with run_group's rule (pickTop, V2_KEEP); every machine then reads the same tag.

Policy (user, 16/12): a machine works only on its home group (--home) until that group's last tier is complete,
then on the group with the most files still to run (files not done in its current tier + every later tier). It
waits when nothing can be claimed right now (tail of a tier, pick not written yet). A claim this machine has seen
for longer than configs x time x 1.25 + 10 min with no result is from a dead machine and is taken again (attempt
k + 1). The lock is the name without any time in it, so two machines can never both win the same attempt.
A machine that starts again under the same host name takes its own claims back at once (the old process is dead),
and reuses the rows of its local CSV for the configs it had already run on a file (same engine / strategy codes).

    uv run python -m tools.groups.tagqueue work --home mixed --slots 2 --out results_q [--max-hours 5.4] [--last v2t3]
    uv run python -m tools.groups.tagqueue status            # OVERALL of `group`
    uv run python -m tools.groups.tagqueue group         (per group: stage, done, machines on it now)
    uv run python -m tools.groups.tagqueue machines      (per machine: state, files now, files done)
    uv run python -m tools.groups.tagqueue collect --out ..\\ketqua_g25\\full-vi\\queue
Pushing needs env G25_TOKEN (or GITHUB_TOKEN) with contents write on the repo; reading needs nothing.
"""

import argparse
import csv
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from nesting_core.strategies import getStrategy
from tools.groups import configs as cfg
from tools.groups import run_group as rg
from tools.groups.common import (
    CSV_FIELDS,
    ENGINE_VERSION,
    STRATEGY,
    STRATEGY_VERSION,
    TIME_LIMIT_S,
    appendRow,
    gitCommit,
    groupDir,
    readFileList,
    runOne,
)

ROOT = rg.ROOT
REPO_URL = "https://github.com/tuongvii2327/hkt-iu.git"
# tangent / oversize: n fixed by geometry, not in the queue
QUEUE_GROUPS = ("mixed", "irregular", "max_mixed",
                "garment", "concave", "circles", "long", "max_polygon", "max_vertices")
ALL_TIERS = ("v2t0", "v2t1", "v2t2", "v2t3", "val", "test", "testx", "valx", "testv")
# valx (user, 18/12): the val files again, with every v2t0 config of delta >= 0 that val did not run; its configs
# come from configs_valx.json (`tagqueue plan-valx`), not from a pick
FIXED_TIERS = ("testx", "valx", "testv")  # testx (user, 18/12): the test files with the configs Tien and Duy chose
# testv (user, 18/12 13:47): the test files with the valx configs that beat the best config of the original val


def tiersUpTo(last):
    """Tiers a queue runs: v2t0 .. last; `valx` is a round of its own (the tags of the earlier tiers may be gone)."""
    if last in FIXED_TIERS:
        return [t for t in FIXED_TIERS if FIXED_TIERS.index(t) <= FIXED_TIERS.index(last)]
    return [t for t in ALL_TIERS[: ALL_TIERS.index(last) + 1] if t not in FIXED_TIERS]
REFRESH_S = 20.0  # a machine reads the tag list at most this often (shared by its slots)
WAIT_S = 60.0  # nothing to claim right now: look again after this
STALE_MARGIN_S = 600.0
HEARTBEAT_S = 300.0  # a working machine moves its heartbeat tag this often
LOST_S = 3 * HEARTBEAT_S + 120  # no heartbeat for this long: the machine is gone (killed, session over)
FETCH_TRIES = 6  # tries of one blob fetch before giving up
EXIT_DONE, EXIT_MORE = 0, 10


def prefix():
    return os.environ.get("G25_QUEUE_PREFIX", "gq")


def _token():
    return os.environ.get("G25_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""


def remoteUrl():
    url = os.environ.get("G25_QUEUE_REMOTE") or REPO_URL
    token = _token()
    if token and url.startswith("https://github.com/"):
        url = url.replace("https://", f"https://x-access-token:{token}@", 1)
    return url


def _clean(text):
    token = _token()
    return text.replace(token, "***") if token else text


def git(args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)


def pushRef(name, content, tries=6):
    """Create tag `name` on the remote pointing to a blob of `content`. True = created, False = it exists."""
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=ROOT, input=content.encode("utf-8"),
                          capture_output=True, check=True).stdout.decode().strip()
    for attempt in range(tries):
        r = git(["push", "--quiet", remoteUrl(), f"{blob}:refs/tags/{name}"])
        if r.returncode == 0:
            return True
        err = _clean(r.stderr)
        if "already exists" in err or "[rejected]" in err:
            return False
        print(f"push {name} failed (try {attempt + 1}): {err.strip()[-300:]}", flush=True)
        time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"cannot push {name}")


def moveRef(name, content):
    """Point tag `name` to a blob of `content`, replacing it if it exists (heartbeats). Never raises."""
    try:
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=ROOT, input=content.encode("utf-8"),
                              capture_output=True, check=True).stdout.decode().strip()
        r = git(["push", "--quiet", "--force", remoteUrl(), f"{blob}:refs/tags/{name}"])
        if r.returncode != 0:
            print(f"heartbeat push failed: {_clean(r.stderr).strip()[-200:]}", flush=True)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"heartbeat push failed: {exc}", flush=True)
        return False


def detectPlatform():
    """actions / kaggle / colab / codespace / gcp / local (env G25_PLATFORM overrides)."""
    env = os.environ
    if env.get("G25_PLATFORM"):
        return env["G25_PLATFORM"]
    if env.get("GITHUB_ACTIONS"):
        return "actions"
    # Colab first: a Colab runtime can also have a /kaggle folder
    if env.get("COLAB_RELEASE_TAG") or Path("/content/sample_data").is_dir():
        return "colab"
    if env.get("KAGGLE_KERNEL_RUN_TYPE") or Path("/kaggle").is_dir():
        return "kaggle"
    if env.get("CODESPACES"):
        return "codespace"
    try:
        if "Google" in Path("/sys/class/dmi/id/product_name").read_text():
            return "gcp"
    except OSError:
        pass
    return "local"


def listRefs(tries=30):
    """{tag name without refs/tags/: blob sha} of the queue."""
    for attempt in range(tries):
        r = git(["ls-remote", remoteUrl(), f"refs/tags/{prefix()}/*"])
        if r.returncode == 0:
            out = {}
            for line in r.stdout.splitlines():
                sha, _, ref = line.partition("\t")
                if ref.startswith("refs/tags/") and not ref.endswith("^{}"):
                    out[ref[len("refs/tags/"):]] = sha
            return out
        print(f"ls-remote failed (try {attempt + 1}): {_clean(r.stderr).strip()[-300:]}", flush=True)
        time.sleep(min(30 * (attempt + 1), 180))
    raise RuntimeError("cannot list the queue tags")


def readBlobs(pattern, shas):
    """Contents of the blobs `shas` (fetched through the tags matching `pattern`, e.g. gq/mixed/v2t0/d/*)."""
    if not shas:
        return {}
    if set(shas) <= _BLOB_CACHE.keys():
        return {sha: _BLOB_CACHE[sha] for sha in shas}
    check = subprocess.run(["git", "cat-file", "--batch-check"], cwd=ROOT, input=("\n".join(shas) + "\n").encode(),
                           capture_output=True, check=False)
    if b" missing" in check.stdout or check.returncode != 0:
        _fetchPattern(pattern)
    out = _catBlobs(shas)
    _BLOB_CACHE.update(out)
    return out


_BLOB_CACHE = {}  # sha -> text; blobs never change, so `watch` reads each one once


def _fetchPattern(pattern):
    local = pattern.replace(f"{prefix()}/", f"{prefix()}f/", 1)
    for attempt in range(FETCH_TRIES):  # GitHub sometimes drops a connection ("Empty reply from server")
        r = git(["fetch", "--quiet", "--no-tags", remoteUrl(), f"+refs/tags/{pattern}:refs/{local}"])
        if r.returncode == 0:
            break
        if attempt + 1 == FETCH_TRIES:
            raise RuntimeError(f"cannot fetch {pattern}: {_clean(r.stderr).strip()[-300:]}")
        print(f"fetch {pattern} failed (try {attempt + 1}), trying again", flush=True)
        time.sleep(5 * (attempt + 1))


def _catBlobs(shas):
    r = subprocess.run(["git", "cat-file", "--batch"], cwd=ROOT, input=("\n".join(shas) + "\n").encode(), capture_output=True,
                       check=False)
    out, data, pos = {}, r.stdout, 0
    while pos < len(data):
        end = data.index(b"\n", pos)
        head = data[pos:end].decode().split(" ")
        if len(head) < 3:  # "<sha> missing"
            pos = end + 1
            continue
        size = int(head[2])
        out[head[0]] = data[end + 1:end + 1 + size].decode("utf-8")
        pos = end + 1 + size + 1
    return out


GATED_TIERS = ("val",)  # user, 18/12: val (and so test) of a group starts only after `tagqueue open --group g`


class Board:
    """State of the queue read from the tag names."""

    def __init__(self, refs, now=None):
        self.refs, self.now = refs, now if now is not None else time.time()
        self.done, self.claims, self.picks, self.opened = {}, {}, {}, set()
        for name, sha in refs.items():
            parts = name.split("/")
            if len(parts) < 4 or parts[0] != prefix():
                continue
            group, tier, kind = parts[1], parts[2], parts[3]
            if kind == "d" and len(parts) == 5:
                self.done.setdefault((group, tier), {})[parts[4]] = sha
            elif kind == "c" and len(parts) == 6 and parts[5].startswith("a"):
                k = int(parts[5][1:].partition("-")[0])
                self.claims.setdefault((group, tier, parts[4]), []).append(k)
            elif kind == "p" and len(parts) == 4:
                self.picks[(group, tier)] = sha
            elif kind == "go" and len(parts) == 4:
                self.opened.add((group, tier))


def tierFiles(group, tier):
    """{file stem: file path relative to data/groups-10000/<group>} of the tier, in list order."""
    if tier in FIXED_TIERS and not rg.filesPath(group, tier).exists():
        return {}  # valx not planned yet (tagqueue plan-valx): an empty tier
    files = readFileList(rg.filesPath(group, tier))
    out = {Path(f).stem: f for f in files}
    if len(out) != len(files):
        raise SystemExit(f"{group} {tier}: two files share a name")
    return out


class Queue:
    """The tiers of the old policy (every queue group, file lists and configs of configs/groups/). plan.JobQueue
    overrides the hooks below for the jobs of a plan."""

    gated = None  # tiers that wait for `tagqueue open` (None = GATED_TIERS)
    view_tiers = None  # tiers the views count (None = VIEW_TIERS)

    def groupNames(self):
        return QUEUE_GROUPS

    def isFixed(self, tier):
        return tier in FIXED_TIERS

    def gatedTiers(self):
        return GATED_TIERS if self.gated is None else self.gated

    def viewTiers(self):
        return VIEW_TIERS if self.view_tiers is None else self.view_tiers

    def path(self, group, name):
        return groupDir(group) / name

    def __init__(self, tiers, time_limit=TIME_LIMIT_S):
        self.tiers, self.time_limit = list(tiers), time_limit
        self.lock = threading.RLock()
        self._board, self._read_at = None, 0.0
        self._configs, self._files = {}, {}
        self.seen = {}  # (group, tier, stem, attempt) -> when this machine first saw that claim

    # ---- reading -------------------------------------------------------------------------------------------
    def board(self, fresh=False):
        with self.lock:
            if fresh or self._board is None or time.time() - self._read_at > REFRESH_S:
                self._board, self._read_at = Board(listRefs()), time.time()
            return self._board

    def files(self, group, tier):
        if (group, tier) not in self._files:
            self._files[(group, tier)] = tierFiles(group, tier)
        return self._files[(group, tier)]

    def configs(self, group, tier, board):
        """Configs of the tier, or None while its pick is not written yet."""
        with self.lock:
            if (group, tier) in self._configs:
                return self._configs[(group, tier)]
            if self.isFixed(tier) and not rg.configPath(group, tier).exists():
                return []  # valx not planned yet: no config, no file
            if tier == self.tiers[0] or self.isFixed(tier):
                found = rg.loadConfigs(group, tier)
            elif (group, tier) in board.picks:
                sha = board.picks[(group, tier)]
                found = json.loads(readBlobs(f"{prefix()}/{group}/{tier}/p", [sha])[sha])
            else:
                return None
            self._configs[(group, tier)] = found
            return found

    def doneRows(self, group, tier, board):
        shas = list(board.done.get((group, tier), {}).values())
        blobs = readBlobs(f"{prefix()}/{group}/{tier}/d/*", shas)
        return [row for sha in shas for row in json.loads(blobs[sha])["rows"]]

    def seedClaims(self, claims, host):
        """Age the open claims from their real claim time; the claims of `host` itself are stale at once (a machine
        that starts again under its old name: the process that made them is gone)."""
        for c in claims:
            key = (c["group"], c["tier"], c["file"], c["attempt"])
            self.seen[key] = float("-inf") if c["host"] == host else min(self.seen.get(key, c["time"]), c["time"])

    def staleSeconds(self, n_configs):
        return n_configs * self.time_limit * 1.25 + STALE_MARGIN_S

    # ---- where a group stands ------------------------------------------------------------------------------
    def view(self, group, board):
        """{"tier", "claimable": [(stem, attempt)], "remaining": files still to run, "finished", "need_pick"}."""
        for i, tier in enumerate(self.tiers):
            files = self.files(group, tier)
            done = board.done.get((group, tier), {})
            todo = [s for s in files if s not in done]
            if not todo:
                continue
            later = sum(len(self.files(group, t)) for t in self.tiers[i + 1:])
            view = {"tier": tier, "claimable": [], "remaining": len(todo) + later, "finished": False,
                    "need_pick": False}
            if tier in self.gatedTiers() and (group, tier) not in board.opened:
                view["gated"] = True  # waits for `tagqueue open`: machines help other groups meanwhile
                return view
            configs = self.configs(group, tier, board)
            if configs is None:
                view["need_pick"] = True
                return view
            stale = self.staleSeconds(len(configs))
            for stem in todo:
                tries = board.claims.get((group, tier, stem), [])
                if not tries:
                    view["claimable"].append((stem, 0))
                    continue
                k = max(tries)
                first = self.seen.setdefault((group, tier, stem, k), board.now)
                if board.now - first > stale:
                    view["claimable"].append((stem, k + 1))
            return view
        return {"tier": None, "claimable": [], "remaining": 0, "finished": True, "need_pick": False}

    def choose(self, board, home, rng):
        """("work", group, tier, stem, attempt) | ("wait",) | ("done",) by the user's policy."""
        views = {g: self.view(g, board) for g in QUEUE_GROUPS}
        if home and not views[home]["finished"] and not views[home].get("gated"):
            order = [home]
        else:
            order = sorted((g for g in QUEUE_GROUPS if views[g]["claimable"]),
                           key=lambda g: (-views[g]["remaining"], g))
        for group in order:
            v = views[group]
            if v["claimable"]:
                stem, attempt = rng.choice(v["claimable"][:50])  # a random early one: fewer clashes between machines
                return ("work", group, v["tier"], stem, attempt)
        if all(v["finished"] for v in views.values()):
            return ("done",)
        return ("wait",)

    # ---- picking the configs of the next tier --------------------------------------------------------------
    def ensurePicks(self, board):
        """Write the pick tag of every tier whose previous tier is complete and that has none yet."""
        made = False
        for group in self.groupNames():
            for tier, nxt in zip(self.tiers, self.tiers[1:], strict=False):
                if (group, nxt) in board.picks or self.isFixed(nxt):
                    continue
                if nxt in self.gatedTiers() and (group, nxt) not in board.opened:
                    break  # the user opens it after looking at the results (tagqueue open)
                done = board.done.get((group, tier), {})
                if any(s not in done for s in self.files(group, tier)):
                    break  # tiers run in order: nothing further to pick in this group
                if self.configs(group, tier, board) is None:
                    break
                made |= self.makePick(group, tier, nxt, board)
                break
        return made

    def makePick(self, group, tier, nxt, board):
        with self.lock:
            board = self.board(fresh=True)
            if (group, nxt) in board.picks:
                return False
            rows = self.doneRows(group, tier, board)
            with tempfile.TemporaryDirectory() as tmp:
                with open(Path(tmp) / "rows.csv", "w", newline="", encoding="utf-8") as fh:
                    w = csv.DictWriter(fh, fieldnames=CSV_FIELDS, extrasaction="ignore")
                    w.writeheader()
                    w.writerows(rows)
                try:
                    winners = rg.pickTop(group, tier, tmp, rg.V2_KEEP[tier])
                except SystemExit as exc:
                    print(f"{group} {tier}: cannot pick ({exc}); g25 alone goes on", flush=True)
                    winners = []
            known = {c["id"]: c for c in self.configs(group, tier, board)}
            chosen = [cfg.baseline(group)] + [
                {"id": cid, "options": known[cid]["options"], "why": known[cid].get("why", "")} for cid in winners]
            created = pushRef(f"{prefix()}/{group}/{nxt}/p", json.dumps(chosen, indent=1))
            print(f"{group} {tier} complete: {nxt} runs g25 + {winners or 'nothing else'}"
                  f"{'' if created else ' (another machine wrote it first)'}", flush=True)
            self._board = None
            return True


class CpuPool:
    """vCPU of the machine shared by its slots: a file holds `threads` of them while it runs, so a 4-thread file on a
    4-vCPU machine runs alone, while 2-thread files run two at a time."""

    def __init__(self, total):
        self.total, self.free = total, total
        self.cond = threading.Condition()

    def take(self, n):
        n = min(n, self.total)
        with self.cond:
            self.cond.wait_for(lambda: self.free >= n)
            self.free -= n

    def give(self, n):
        with self.cond:
            self.free += min(n, self.total)
            self.cond.notify_all()


def runWork(args):
    from tools.groups import plan as qp  # plan imports this module

    queue = Queue(tiersUpTo(args.last), args.time)  # old policy; also reads the tags for every job of a plan
    cpus = CpuPool(os.cpu_count() or 2)
    plan_state, updater = qp.PlanState(queue, cpus.total), qp.Updater()
    host = args.host or os.environ.get("G25_HOST") or __import__("platform").node()
    out = Path(args.out)
    csv_path = out / f"queue_{host}_e{ENGINE_VERSION}_s{STRATEGY_VERSION}.csv"
    commit = gitCommit(ROOT)
    deadline = time.time() + args.max_hours * 3600 if args.max_hours else None
    if os.environ.get("G25_DEADLINE"):  # started again by a code update: keep the first run's deadline
        deadline = min(deadline or float("inf"), float(os.environ["G25_DEADLINE"]))
    print(f"queue: home={args.home or '-'} tiers={queue.tiers[0]}..{queue.tiers[-1]} slots={args.slots} x "
          f"{args.threads} threads, {args.time:g} s; tags {prefix()}/...; csv {csv_path}; code {commit[:8]}", flush=True)
    print_lock = threading.Lock()
    stopped = {"by_time": False, "idle": False}
    control = {"update": None}  # commit the plan wants: slots take no new file, the machine updates when they end
    count = {"files": 0}
    busy = {}  # slot -> running file {"group", "tier", "file", "since"}
    started = int(time.time())
    platform_name = detectPlatform()
    beat_name = f"{prefix()}/_m/{host}"
    finished = threading.Event()
    reuse = readOwnRows(csv_path)
    try:
        board0 = queue.board(fresh=True)
        claims = readActiveClaims(board0)
        queue.seedClaims(claims, host)
        mine = sum(1 for c in claims if c["host"] == host)
        if mine or reuse:
            print(f"queue: {mine} files still claimed by {host} (taken back now), {len(reuse)} rows in the local CSV "
                  f"can be reused", flush=True)
    except (RuntimeError, OSError) as exc:
        print(f"queue: cannot read the open claims ({exc}); stale claims are found after the usual delay", flush=True)

    def beat(state):
        with print_lock:
            running = [dict(v, slot=j) for j, v in sorted(busy.items())]
        moveRef(beat_name, json.dumps({
            "host": host, "platform": platform_name, "home": args.home, "slots": args.slots,
            "threads": args.threads, "cpus": os.cpu_count(), "running": running, "files_done": count["files"],
            "state": state, "started": started, "time": int(time.time()), "commit": commit,
            "plan": bool(plan_state.plan)}))

    def beating():
        while not finished.wait(HEARTBEAT_S):
            beat("updating" if control["update"] else "working")

    def pickWork(board, rng):
        """("work", queue, group, tier, stem, attempt) | ("wait",) | ("done",) | ("update",)."""
        plan = plan_state.refresh(board)
        if plan is None:  # no plan: the old policy (--home, --last)
            if queue.ensurePicks(board):
                return None
            choice = queue.choose(board, args.home, rng)
            return ("work", queue, *choice[1:]) if choice[0] == "work" else choice
        if updater.wanted(plan):
            return ("update",)
        if plan_state.ensurePicks(board):
            return None
        return plan_state.choose(board, args.home, rng)

    def cancelled(q):
        """True when the plan turned the job of `q` off with cancel: the file in flight is given back."""
        if not isinstance(q, qp.JobQueue):
            return False
        plan_state.refresh(queue.board())
        job = plan_state.job(q.job["id"])
        return bool(job and not job["on"] and job.get("cancel"))

    def slot(j):
        rng = random.Random(f"{host}-{j}-{time.time()}")
        idle_since = None
        while not control["update"]:
            board = queue.board()
            choice = pickWork(board, rng)
            if choice is None:  # wrote a pick: read again
                continue
            if choice[0] == "update":
                control["update"] = plan_state.plan["code_rev"]
                print(f"slot {j}: the plan wants code {control['update'][:8]}; no new file here", flush=True)
                return
            if choice[0] == "done":
                return
            if choice[0] == "wait":
                if deadline and time.time() > deadline:
                    stopped["by_time"] = True
                    return
                limit = (plan_state.plan or {}).get("idle_exit_min", {}).get(platform_name)
                idle_since = idle_since or time.time()
                if limit and time.time() - idle_since > float(limit) * 60:
                    stopped["idle"] = True
                    return
                time.sleep(WAIT_S * rng.uniform(0.7, 1.3))
                continue
            idle_since = None
            _, q, group, tier, stem, attempt = choice
            configs = q.configs(group, tier, board)
            limit_s = q.time_limit
            threads = int(q.job["threads"]) if isinstance(q, qp.JobQueue) else args.threads
            if deadline and time.time() + len(configs) * limit_s > deadline:
                stopped["by_time"] = True
                return
            cpus.take(threads)  # wait until this machine has `threads` free vCPU (a 4-thread file waits for the others)
            try:
                claim = f"{prefix()}/{group}/{tier}/c/{stem}/a{attempt}"
                if not pushRef(claim, json.dumps({"host": host, "slot": j, "time": int(time.time())})):
                    queue.board(fresh=True)
                    continue
                name = q.files(group, tier)[stem]
                with print_lock:
                    busy[j] = {"group": group, "tier": tier, "file": stem, "since": int(time.time())}
                if count["files"] == 0 and len(busy) == 1:
                    beat("working")  # show up at once, not only after 5 min
                rows, given_back = [], False
                for config in configs:
                    if cancelled(q):
                        given_back = True
                        break
                    old = reuse.get((group, tier, config["id"], name))
                    if old is not None:
                        rows.append(old)
                        continue
                    result = runOne(q.path(group, name), config["options"], limit_s, threads, host)
                    row = {"group": group, "tier": tier, "config_id": config["id"], "file": name,
                           **{k: result[k] for k in ("n", "n_max", "area_ratio", "WA", "valid", "time_s", "threads",
                                                     "host")},
                           "git_commit": commit, "strategy": result.get("strategy", STRATEGY),
                           "strategy_version": result.get("strategy_version", STRATEGY_VERSION),
                           "engine_version": ENGINE_VERSION}
                    rows.append(row)
                    reuse[(group, tier, config["id"], name)] = row  # a file given back and taken again reuses it
                    with print_lock:
                        appendRow(csv_path, row)
                        print("CSV|" + "|".join(str(row.get(k, "")) for k in CSV_FIELDS), flush=True)
                if given_back:
                    gone = qp.deleteRef(claim)
                    with print_lock:
                        busy.pop(j, None)
                        print(f"{group} {tier} {stem}: job {q.job['id']} turned off with cancel, file given back "
                              f"({'claim removed' if gone else 'claim NOT removed: taken again after the stale delay'})",
                              flush=True)
                    queue.board(fresh=True)
                    continue
                created = pushRef(f"{prefix()}/{group}/{tier}/d/{stem}", json.dumps({"host": host, "rows": rows}))
                with print_lock:
                    busy.pop(j, None)
                    count["files"] += 1
                    best = max(rows, key=lambda r: (int(r["n"]), -float(r["time_s"])))
                    print(f"[{count['files']}] {group} {tier} {stem} a{attempt}: {len(rows)} configs, best n={best['n']}/"
                          f"{best['n_max']} ({best['config_id']}){'' if created else ' (result already there)'}",
                          flush=True)
                queue.board(fresh=True)
            finally:
                cpus.give(threads)

    if args.keep_awake:
        rg.keepAwake(True)
    beat("working")
    threading.Thread(target=beating, daemon=True).start()
    try:
        while True:
            threads = [threading.Thread(target=slot, args=(j,), daemon=True) for j in range(args.slots)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            if not control["update"]:
                break
            beat("updating")
            print(f"update: every slot is free; taking code {control['update'][:8]}", flush=True)
            if updater.run(plan_state.plan):
                finished.set()
                beat("stopped (updating)")
                if args.keep_awake:
                    rg.keepAwake(False)
                return qp.restartSelf(args.argv, deadline)
            control["update"] = None  # could not update: go on with this code, try again later
    finally:
        if not finished.is_set():
            finished.set()
            beat("stopped (time limit)" if stopped["by_time"] else "stopped (idle)" if stopped["idle"]
                 else "stopped (queue done)")
            if args.keep_awake:
                rg.keepAwake(False)
    if stopped["by_time"]:
        print("STOPPED BY TIME LIMIT WITH WORK LEFT", flush=True)
        return EXIT_MORE
    print("queue: nothing left for this machine" if stopped["idle"] else "queue: every group is done", flush=True)
    return EXIT_DONE


def _strategyVersion(name):
    """Current code of the strategy a row was run with (strip when the row has none)."""
    try:
        return getStrategy(name or STRATEGY).STRATEGY_VERSION
    except Exception:  # noqa: BLE001 (an unknown name never matches)
        return None


def readOwnRows(csv_path):
    """{(group, tier, config_id, file): row} of this machine's local CSV with the current engine / strategy codes."""
    path = Path(csv_path)
    if not path.exists():
        return {}
    out = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if (str(row.get("engine_version")) == str(ENGINE_VERSION)
                    and str(row.get("strategy_version")) == str(_strategyVersion(row.get("strategy")))
                    and row.get("n") not in (None, "")):
                out[(row["group"], row["tier"], row["config_id"], row["file"])] = row
    return out


def runStatus(args):
    if not args.exit_code:  # people: the OVERALL part of `group`; workflows (--exit-code) keep the short table
        snap = takeSnapshot()
        print(f"STATUS  {time.strftime('%d/%m %H:%M', time.localtime(snap['now']))}", end="")
        printOverall(snap)
        return EXIT_DONE
    queue = Queue(tiersUpTo(args.last))
    board = queue.board(fresh=True)
    entries = planEntries(queue, board)
    if entries is not None:  # a plan: work left = files of the jobs ON and ready (a job not ready holds no machine)
        left = 0
        for name, q, group in entries:
            v = q.view(group, board)
            if not v.get("not_ready"):
                left += v["remaining"]
                print(f"{name:12s} stage {v['tier'] or 'done'} | files left {v['remaining']}")
        print(f"files left in the jobs ON: {left}")
        return EXIT_MORE if args.exit_code and left else EXIT_DONE
    left = 0
    for group in QUEUE_GROUPS:
        cells = []
        for tier in queue.tiers:
            files = queue.files(group, tier)
            done = sum(1 for s in files if s in board.done.get((group, tier), {}))
            active = sum(1 for s in files if s not in board.done.get((group, tier), {})
                         and board.claims.get((group, tier, s)))
            has_cfg = tier == queue.tiers[0] or (group, tier) in board.picks
            cells.append(f"{tier} {done}/{len(files)}" + (f" (+{active} running)" if active else "")
                         + ("" if has_cfg else " [no pick yet]"))
        v = queue.view(group, board)
        left += v["remaining"]
        print(f"{group:10s} " + " | ".join(cells) + f" | files left {v['remaining']}")
    print(f"files left in all groups: {left}")
    return EXIT_MORE if args.exit_code and left else EXIT_DONE


def readMachines():
    """Heartbeats of every machine that ever worked on the queue."""
    local = f"refs/{prefix()}f/_m"
    r = git(["fetch", "--quiet", "--prune", "--no-tags", remoteUrl(), f"+refs/tags/{prefix()}/_m/*:{local}/*"])
    if r.returncode != 0:
        raise RuntimeError(f"cannot fetch the heartbeats: {_clean(r.stderr).strip()[-300:]}")
    shas = git(["for-each-ref", "--format=%(objectname)", local]).stdout.split()
    if not shas:
        return []
    r = subprocess.run(["git", "cat-file", "--batch"], cwd=ROOT, input=("\n".join(shas) + "\n").encode(),
                       capture_output=True, check=False)
    out, data, pos = [], r.stdout, 0
    while pos < len(data):
        end = data.index(b"\n", pos)
        size = int(data[pos:end].decode().split(" ")[2])
        try:
            out.append(json.loads(data[end + 1:end + 1 + size].decode("utf-8")))
        except ValueError:
            pass
        pos = end + 1 + size + 1
    return out


def readActiveClaims(board):
    """[{"host", "slot", "time", "group", "tier", "file"}] of the files claimed and not done yet (last attempt)."""
    active = {}
    for (group, tier, stem), tries in board.claims.items():
        if stem in board.done.get((group, tier), {}):
            continue
        name = f"{prefix()}/{group}/{tier}/c/{stem}/a{max(tries)}"
        if name in board.refs:
            active.setdefault((group, tier), []).append((stem, board.refs[name], max(tries)))
    out = []
    for (group, tier), items in active.items():
        blobs = readBlobs(f"{prefix()}/{group}/{tier}/c/*", sorted({sha for _, sha, _ in items}))
        for stem, sha, attempt in items:
            try:
                info = json.loads(blobs[sha])
            except (KeyError, ValueError):
                info = {}
            out.append({"host": info.get("host", "?"), "slot": info.get("slot"), "time": info.get("time", 0),
                        "group": group, "tier": tier, "file": stem, "attempt": attempt})
    return out


HOST_PLATFORMS = (("gh_", "actions"), ("kag", "kaggle"), ("colab", "colab"), ("cs", "codespace"), ("gcp", "gcp"),
                  ("local", "local"))


def guessPlatform(host):
    """Platform from a host name of the guide (gh_q1_3, kag1, colab2, cs1, gcp, local); '?' otherwise."""
    return next((p for start, p in HOST_PLATFORMS if host.lower().startswith(start)), "?")


def _platformOf(host, beat):
    """Platform of a machine: a colab* / kag* host name wins (older code sent 'kaggle' from Colab), then the heartbeat."""
    if guessPlatform(host) in ("colab", "kaggle"):  # the host name says it; the detection can mix the two up
        return guessPlatform(host)
    return (beat or {}).get("platform") or guessPlatform(host)


PLATFORM_ORDER = ("actions", "gcp", "kaggle", "colab", "codespace", "local", "?")
VIEW_TIERS = ("v2t0", "v2t1", "v2t2", "v2t3", "val", "test", "testx", "valx", "testv")  # val + test run in the queue too (16/12)


def _natural(host):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", host)]


def _ago(seconds):
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        return f"{seconds // 3600}h{seconds % 3600 // 60:02d}"
    return f"{seconds // 60}m" if seconds >= 60 else f"{seconds}s"


def _hours(h):
    if h is None:
        return "-"
    return f"{h:.1f}h" if h >= 1 or h == 0 else f"{h * 60:.0f}m"


def readDoneHosts(board, test_secs=None):
    """{(group, tier): {host: files done}} from the result tags. When `test_secs` is a dict, it also gets
    {group: [seconds of each test run]} (time_s of every row), for the wait estimate."""
    out = {}
    for (group, tier), done in board.done.items():
        shas = sorted(set(done.values()))
        blobs = readBlobs(f"{prefix()}/{group}/{tier}/d/*", shas)
        counts = out.setdefault((group, tier), {})
        for sha in done.values():
            try:
                doc = json.loads(blobs[sha])
            except (KeyError, ValueError):
                doc = {}
            host = doc.get("host", "?")
            counts[host] = counts.get(host, 0) + 1
            if test_secs is not None:
                for row in doc.get("rows", []):
                    try:
                        test_secs.setdefault(group, []).append(float(row["time_s"]))
                    except (KeyError, TypeError, ValueError):
                        pass
    return out


def remainingWork(queue, board, group, stage, counts, running, sec_per_test):
    """(slot-seconds to finish the current stage, slot-seconds to finish every tier) of a group: files left x configs
    x mean seconds of one test; the `running` files of the stage count as half done; tiers whose configs are not
    picked yet use V2_KEEP of the tier before + g25."""
    if stage is None:
        return 0.0, 0.0
    tiers = list(queue.tiers)
    stage_s = total_s = 0.0
    for i in range(tiers.index(stage), len(tiers)):
        tier = tiers[i]
        if tier not in queue.viewTiers():
            break  # val / test are not in the queue
        configs = queue.configs(group, tier, board)
        n_cfg = len(configs) if configs else rg.V2_KEEP.get(tiers[i - 1], 0) + 1
        done, total = counts.get(tier, (0, len(queue.files(group, tier))))
        left = total - done - (running / 2 if tier == stage else 0)
        work = max(0.0, left) * n_cfg * sec_per_test
        total_s += work
        if tier == stage:
            stage_s = work
    return stage_s, total_s


def estimateWait(queue, board, group, stage, counts, running, sec_per_test):
    """(hours to finish the current stage, hours to finish every tier) at the current speed, or (None, None) when
    no file of the group runs now. Work = files left x configs x mean seconds of one test; a running file counts
    as half done; tiers whose configs are not picked yet are counted with V2_KEEP of the tier before + g25.
    Speed = files of the group running now (one file per slot). Rough: machines move between groups."""
    if stage is None:
        return 0.0, 0.0
    if not running:
        return None, None
    stage_s, total_s = remainingWork(queue, board, group, stage, counts, running, sec_per_test)
    return stage_s / running / 3600, total_s / running / 3600


def buildSnapshot(queue, board, claims, beats, done_hosts, now=None, test_secs=None, entries=None):
    """Everything the `machines` and `group` views print, from one read of the queue.

    A claim is live when its machine still works on it: the claim is newer than the start of the machine's current
    process (heartbeat), or, for a machine without heartbeat (older code), it is not older than the stale delay.
    Other claims are dead (left by a process that is gone); they are taken back after the stale delay, or at once
    when a machine starts again under the same name. entries = [(row name, queue, group)] (default: every queue
    group with `queue`; a plan gives one row per job ON and group)."""
    now = now if now is not None else time.time()
    beats = {b["host"]: b for b in beats}
    machines = {}

    def machine(host):
        if host not in machines:
            b = beats.get(host)
            machines[host] = {"host": host, "platform": _platformOf(host, b),
                              "home": (b or {}).get("home", ""), "slots": (b or {}).get("slots"), "beat": b,
                              "live": [], "dead": [], "done": {}}
        return machines[host]

    for host in beats:
        machine(host)
    for (group, tier), counts in done_hosts.items():
        for host, n in counts.items():
            machine(host)["done"][(group, tier)] = n
    for c in claims:
        m = machine(c["host"])
        b = m["beat"]
        if b is not None:
            gone = b.get("state", "").startswith("stopped") or now - b.get("time", 0) > LOST_S
            live = not gone and c["time"] >= b.get("started", 0) - 5
        else:
            configs = queue.configs(c["group"], c["tier"], board) or []
            live = now - c["time"] <= queue.staleSeconds(max(1, len(configs)))
        m["live" if live else "dead"].append(c)
    for m in machines.values():
        b = m["beat"]
        if b is not None:
            if b.get("state", "").startswith("stopped"):
                m["state"] = "stopped" + (" (time limit)" if "time" in b["state"] else "")
            elif now - b.get("time", 0) > LOST_S:
                m["state"] = "lost"
            else:
                m["state"] = "running" if m["live"] else "idle"
        else:  # no heartbeat: only its files tell
            m["state"] = "running*" if m["live"] else "idle*"
        m["live"].sort(key=lambda c: c["time"])
    test_secs = test_secs or {}
    every = [s for secs in test_secs.values() for s in secs]
    fallback = sum(every) / len(every) if every else float(queue.time_limit)
    groups = {}
    for row_name, queue, group in entries or [(g, queue, g) for g in QUEUE_GROUPS]:
        gview = queue.view(group, board)
        stage = None if gview.get("not_ready") else gview["tier"]
        # the stage is always shown, even val / test (a group past v2t3 waits there)
        tiers = [t for t in queue.tiers if t in queue.viewTiers() or t == stage or board.done.get((group, t))
                 or (group, t) in board.picks]
        counts = {t: (len(board.done.get((group, t), {})), len(queue.files(group, t))) for t in tiers}
        holders = {}
        for m in machines.values():
            files = [c for c in m["live"] if c["group"] == group and c["tier"] == stage]
            if files:
                holders[m["host"]] = files
        dead = [c for m in machines.values() for c in m["dead"] if c["group"] == group]
        picked = stage in (None, queue.tiers[0]) or (group, stage) in board.picks
        secs = test_secs.get(group)
        per_test = sum(secs) / len(secs) if secs else fallback
        running = sum(len(f) for f in holders.values())
        wait = estimateWait(queue, board, group, stage, counts, running, per_test)
        work = remainingWork(queue, board, group, stage, counts, running, per_test)[1]
        stage_cfg = queue.configs(group, stage, board) if stage else None
        groups[row_name] = {"group": group, "n_cfg": len(stage_cfg) if stage_cfg else "",
                            "stage": stage, "not_ready": bool(gview.get("not_ready")),
                            "counts": counts, "holders": holders, "dead": dead, "picked": picked,
                         "sec_per_test": per_test, "wait": wait, "work": work, "gated": bool(gview.get("gated"))}
    # every group together: all the work left over all the slots of the machines that are alive now
    slots = sum(max(m["slots"] or 0, len(m["live"])) for m in machines.values()
                if m["state"].startswith(("running", "idle")))
    all_h = sum(g["work"] for g in groups.values()) / slots / 3600 if slots else None
    return {"now": now, "machines": machines, "groups": groups, "all_hours": all_h, "slots": slots}


def _sortedMachines(snap):
    return sorted(snap["machines"].values(), key=lambda m: (
        PLATFORM_ORDER.index(m["platform"]) if m["platform"] in PLATFORM_ORDER else len(PLATFORM_ORDER),
        _natural(m["host"])))


def _cell(c, now):
    return f"{c['file'][:8]}{'(a' + str(c['attempt']) + ')' if c['attempt'] else ''} {_ago(now - c['time'])}"


def _fileList(files, now, per_line=6, indent=8):
    """Lines '<group> <tier>: file time, file time, ...', wrapped every `per_line` files."""
    by = {}
    for c in files:
        by.setdefault((c["group"], c["tier"]), []).append(_cell(c, now))
    lines = []
    for (group, tier), cells in by.items():
        head = f"{group} {tier}: "
        for i in range(0, len(cells), per_line):
            lines.append("".ljust(indent) + (head if i == 0 else "".ljust(len(head))) + ", ".join(cells[i:i + per_line]))
    return lines


def printMachines(snap, show_all=False):
    now = snap["now"]
    print(f"MACHINES  {time.strftime('%d/%m %H:%M', time.localtime(now))}")
    print("  state: running = working on files | idle = alive, waiting (tail of a tier) | lost = no heartbeat > 17 min")
    print("         * = machine on code without heartbeat: its state comes only from the files it holds")
    print(f"  {'host':<14}{'platform':<11}{'state':<20}{'files now':>9}{'done before':>13}")
    last = None
    for m in _sortedMachines(snap):
        if not show_all and m["state"].startswith(("stopped", "lost")) and not m["live"]:
            b = m["beat"]
            if b and now - b.get("time", 0) > 3600:
                continue
        if m["platform"] != last:
            print(f"  -- {m['platform']} " + "-" * 50)
            last = m["platform"]
        done = sum(m["done"].values())
        slots = f"/{m['slots']}" if m["slots"] else ""
        print(f"  {m['host']:<14}{m['platform']:<11}{m['state']:<20}{str(len(m['live'])) + slots:>9}{done:>13}")
        for line in _fileList(m["live"], now):
            print(line)
        if m["dead"]:
            print(f"        + {len(m['dead'])} files still locked by a dead earlier run of {m['host']} "
                  f"(taken back when {m['host']} has a free slot, or by others after the stale delay)")
    printOverall(snap)


def printMachinesShort(snap, show_all=False, width=120):
    """Grid, one block per platform: `name 2/2` = files running / slots, `name(i)` idle, `name(x)` stopped,
    `name(!)` lost (no heartbeat > 17 min). No file names, so it fits on one screen. Stopped / lost machines
    older than 1 h are left out unless show_all."""
    now = snap["now"]
    print("MACHINES  name files/slots | (i) idle | (x) stopped | (!) lost")
    blocks = {}
    for m in _sortedMachines(snap):
        state = m["state"]
        if not show_all and state.startswith(("stopped", "lost")) and not m["live"]:
            b = m["beat"]
            if not b or now - b.get("time", 0) > 3600:
                continue
        if state.startswith("running") or m["live"]:
            mark = f" {len(m['live'])}/{m['slots']}" if m["slots"] else f" {len(m['live'])}"
        else:
            mark = "(i)" if state.startswith("idle") else "(x)" if state.startswith("stopped") else "(!)"
        blocks.setdefault(m["platform"], []).append(m["host"] + mark)
    cell = max((len(x) for items in blocks.values() for x in items), default=10) + 2
    cols = max(1, (width - 11) // cell)
    for platform, items in blocks.items():
        busy = sum(1 for x in items if not x.endswith(")"))
        for k in range(0, len(items), cols):
            head = f"  {platform:<9}" if k == 0 else " " * 11
            print(head + "".join(x.ljust(cell) for x in items[k:k + cols]).rstrip())
        print(f"{'':11}({busy}/{len(items)} running)")


def printGroups(snap):
    now = snap["now"]
    print(f"GROUPS  {time.strftime('%d/%m %H:%M', time.localtime(now))}")
    for group, g in snap["groups"].items():
        stage = g["stage"]
        print()
        if g.get("not_ready"):
            print(f"== {group}: not ready yet (no data / file list / configs in this checkout) ==")
            continue
        if stage is None:
            print(f"== {group}: every tier done ==")
            continue
        done, total = g["counts"][stage]
        running = sum(len(f) for f in g["holders"].values())
        print(f"== {group}: stage {stage}  done {done}/{total}  running {running} files on {len(g['holders'])} "
              f"machines  left {total - done - running}  wait ~{_hours(g['wait'][0])} stage, "
              f"~{_hours(g['wait'][1])} all tiers =="
              + ("" if g["picked"] else "  (configs of this stage not picked yet)"))
        done_here = {m["host"]: m["done"].get((g.get("group", group), stage), 0) for m in snap["machines"].values()}
        for host in sorted(g["holders"], key=_natural):
            files = g["holders"][host]
            word = "file " if len(files) == 1 else "files"
            first = ", ".join(_cell(c, now) for c in files[:6])
            print(f"   {host:<14}done {done_here.get(host, 0):>3} | running {len(files):>2} {word}: {first}")
            for i in range(6, len(files), 6):
                print("".ljust(45) + ", ".join(_cell(c, now) for c in files[i:i + 6]))
        if g["dead"]:
            by = {}
            for c in g["dead"]:
                by[c["host"]] = by.get(c["host"], 0) + 1
            print("   dead locks (run gone, file not done yet): "
                  + ", ".join(f"{h} {n}" for h, n in sorted(by.items())))
    print()
    print("== jobs and their order: `tagqueue plan show` ==")
    printOverall(snap)


def printOverall(snap, only_tiers=None):
    machines = snap["machines"].values()
    running = [m for m in machines if m["state"].startswith("running")]
    idle = [m for m in machines if m["state"].startswith("idle")]
    lost = [m for m in machines if m["state"] == "lost"]
    print()
    print("OVERALL")
    per = {}
    for m in running + idle:
        p = per.setdefault(m["platform"], [0, 0, 0])
        p[0] += 1
        p[1] += m["state"].startswith("running")
        p[2] += len(m["live"])
    print(f"  machines: {len(running)} running, {len(idle)} idle, {len(lost)} lost;  files running: "
          f"{sum(len(m['live']) for m in machines)} (1 file = 1 process = 2 threads)")
    for name in sorted(per, key=lambda n: PLATFORM_ORDER.index(n) if n in PLATFORM_ORDER else 99):
        n, r, f = per[name]
        print(f"    {name:<11}{n:>3} machines ({r} running), {f} files running")
    if snap.get("plan"):
        printPlanOverall(snap)
        return
    tiers = list(dict.fromkeys(t for g in snap["groups"].values() for t in g["counts"]))
    tiers = [t for t in ALL_TIERS if t in tiers] + [t for t in tiers if t not in ALL_TIERS]
    if only_tiers:
        tiers = [t for t in tiers if t in only_tiers] or tiers
    print("  files done per tier, and hours left at the current speed (files of the group running now):")
    print(f"    {'group':<11}" + "".join(f"{t:>12}" for t in tiers)
          + f"{'s/test':>8}{'stage left':>12}{'all left':>10}{'all':>8}")
    for k, (group, g) in enumerate(snap["groups"].items()):
        cells = ["{}/{}".format(*g["counts"][t]) if t in g["counts"] else "-" for t in tiers]
        stage_h, all_h = g["wait"]
        name = group + (" #" if g.get("gated") else "") + (" ~" if g.get("not_ready") else "")
        total = f"{_hours(snap.get('all_hours')):>8}" if k == 0 else ""  # one number: every group, all machines now
        print(f"    {name:<11}" + "".join(f"{c:>12}" for c in cells) + f"{g['sec_per_test']:>8.0f}"
              f"{_hours(stage_h):>12}{_hours(all_h):>10}{total}")
    print(f"    (- = no file of the group running now; all = hours for every group together with the "
          f"{snap.get('slots', 0)} slots of the machines alive now; rough, machines move between groups)")
    if any(v.get("not_ready") for v in snap["groups"].values()):
        print("  ~ not ready yet (no data / file list / configs in this checkout): starts by itself when they come")
    gated = [g for g, v in snap["groups"].items() if v.get("gated")]
    if gated:
        print(f"  # v2t3 done, val waits for you: look at the results, then "
              f"`tagqueue open --group {' '.join(gated)}`")


def planEntries(queue, board, with_plan=False):
    """[(row name, job queue, group)] of the jobs ON in the plan, or None without a plan (with_plan: also the plan
    and {row name: job id})."""
    from tools.groups import plan as qp

    state = qp.PlanState(queue)
    plan = state.refresh(board)
    if plan is None:
        return (None, None, None) if with_plan else None
    names = [g for j in plan["jobs"] for g in j["groups"]]
    rows = [((g if names.count(g) == 1 else f"{j['id']}:{g}"), state.queues[j["id"]], g, j["id"])
            for j in plan["jobs"] if j["on"] for g in j["groups"]]
    entries = [r[:3] for r in rows]
    return (entries, plan, {r[0]: r[3] for r in rows}) if with_plan else entries


def printPlanOverall(snap):
    """OVERALL with a plan: one row per job and group in plan order (what the machines take first is on top)."""
    plan, row_job = snap["plan"], snap.get("row_job", {})
    commits = {}
    for m in snap["machines"].values():
        if m["state"].startswith(("running", "idle")):
            c = str((m["beat"] or {}).get("commit", "?"))[:8]
            commits[c] = commits.get(c, 0) + 1
    def mark(c):  # ok = this commit holds the plan's code_rev (a machine on it never updates)
        base = c.split("-")[0]
        ok = not plan["code_rev"] or git(["merge-base", "--is-ancestor", plan["code_rev"], base]).returncode == 0
        return f"{c} {commits[c]} ({'ok' if ok else 'OLD: updates itself or needs a restart'})"

    print(f"  plan: code {plan['code_rev'][:8] or '-'}; machines alive by code: "
          + (", ".join(mark(c) for c in sorted(commits)) or "-"))
    print(f"  {'#':>2} {'job':<11}{'group':<13}{'stage':<7}{'stage done':>11}{'cfg':>5}{'run':>5}"
          f"{'all tiers':>11}{'left':>8}")
    order = {j["id"]: k for k, j in enumerate(plan["jobs"], 1)}
    for row, g in snap["groups"].items():
        job = row_job.get(row, "?")
        group = g.get("group", row)
        head = f"  {order.get(job, 0):>2} {job[:10]:<11}{group[:12]:<13}"
        if g.get("not_ready"):
            print(head + "not ready (no data / file list / configs yet): starts by itself")
            continue
        done_all = sum(c[0] for c in g["counts"].values())
        total_all = sum(c[1] for c in g["counts"].values())
        run = sum(len(f) for f in g["holders"].values())
        stage = g["stage"]
        if stage is None:
            print(head + f"{'done':<7}{'':>11}{'':>5}{run:>5}{f'{done_all}/{total_all}':>11}{'0':>8}")
            continue
        done, total = g["counts"][stage]
        print(head + f"{stage[:6]:<7}{f'{done}/{total}':>11}{(str(g.get('n_cfg', '')) or '-'):>5}{run:>5}"
              f"{f'{done_all}/{total_all}':>11}{_hours(g['work'] / 3600):>8}"
              + ("" if g["picked"] else "  (pick not written yet)"))
    off = [f"{k}. {j['id']}" for k, j in enumerate(plan["jobs"], 1) if not j["on"]]
    print(f"  left = slot-hours of work; all jobs together: ~{_hours(snap.get('all_hours'))} with the "
          f"{snap.get('slots', 0)} slots alive now" + (f"; OFF: {', '.join(off)}" if off else ""))


def takeSnapshot():
    queue = Queue(ALL_TIERS)
    board = queue.board(fresh=True)
    entries, plan, row_job = planEntries(queue, board, with_plan=True)
    if entries is not None:  # a plan: one row per job ON and group, in plan order
        test_secs = {}
        done_hosts = readDoneHosts(board, test_secs)
        snap = buildSnapshot(queue, board, readActiveClaims(board), readMachines(), done_hosts, test_secs=test_secs,
                             entries=entries)
        snap["plan"], snap["row_job"] = plan, row_job
        return snap
    if any(f"/{t}/" in name for name in board.refs for t in FIXED_TIERS):
        queue = Queue(list(FIXED_TIERS))  # testx / valx round: the tiers of the main round are (being) deleted
        board = queue.board(fresh=True)
    test_secs = {}
    done_hosts = readDoneHosts(board, test_secs)
    return buildSnapshot(queue, board, readActiveClaims(board), readMachines(), done_hosts, test_secs=test_secs)


def runMachines(args):
    printMachines(takeSnapshot(), args.all)
    return EXIT_DONE


def runGroups(args):
    printGroups(takeSnapshot())
    return EXIT_DONE


def runWatch(args):
    os.system("")  # turn on ANSI codes in the Windows console
    sys.stdout.write("\033[?1049h\033[?25l")  # own screen (like htop), hide the cursor
    try:
        return _watchLoop(args)
    except KeyboardInterrupt:
        return EXIT_DONE
    finally:
        sys.stdout.write("\033[?25h\033[?1049l")  # back to the normal screen
        sys.stdout.flush()


def _drawInPlace(text, status, top=0):
    """Write lines top.. of `text` over the old screen (no scrolling of the terminal itself); clear what is left.
    Returns the top actually used (kept inside the text)."""
    import shutil
    size = shutil.get_terminal_size((120, 40))
    lines = text.rstrip("\n").split("\n")
    room = max(1, size.lines - 1)
    top = max(0, min(top, len(lines) - room))
    shown = lines[top:top + room]
    if len(lines) > room:
        status = f"[lines {top + 1}-{top + len(shown)} of {len(lines)}, up/down/PgUp/PgDn/Home/End to scroll]  " + status
    out = "\033[H" + "".join(line[:size.columns - 1] + "\033[K\n" for line in shown) + status[:size.columns - 1]
    sys.stdout.write(out + "\033[K\033[J")
    sys.stdout.flush()
    return top


def _readKey():
    """A scroll step from the keyboard, or None (Windows: msvcrt; elsewhere no keys, the screen still works)."""
    try:
        import msvcrt
    except ImportError:
        return None
    if not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        return {"H": -1, "P": 1, "I": -20, "Q": 20, "G": -10**6, "O": 10**6}.get(msvcrt.getwch())
    return {"k": -1, "j": 1, "q": "quit"}.get(ch)


def _watchText(args, started):
    import contextlib
    import io
    import shutil
    buf = io.StringIO()
    snap = takeSnapshot()
    fixed = [t for t in FIXED_TIERS if any(t in g["counts"] for g in snap["groups"].values())]
    with contextlib.redirect_stdout(buf):
        print(f"WATCH  {time.strftime('%d/%m %H:%M:%S', time.localtime(snap['now']))}"
              f"  (read in {time.time() - started:.0f}s, every {args.every}s, q / Ctrl+C to stop)", end="")
        printOverall(snap, None if args.all_tiers else fixed)
        print()
        printMachinesShort(snap, args.all, shutil.get_terminal_size((120, 40)).columns - 1)
    return buf.getvalue()


def _watchLoop(args):
    """Live screen: OVERALL + the machines. A thread reads the queue every `--every` seconds (only new tags after
    the first read); meanwhile the screen redraws every 0.1 s on keys / resize and counts down."""
    state = {"text": "reading the queue for the first time (1-2 min)...", "note": "", "next": 0.0, "busy": True}

    def reader():
        while True:
            started = time.time()
            state["busy"] = True
            try:
                state["text"], state["note"] = _watchText(args, started), ""
            except (RuntimeError, OSError) as err:
                state["note"] = f"  last read failed, showing the old data: {str(err)[:80]}"
            state["busy"] = False
            state["next"] = started + max(args.every, time.time() - started + 1)
            time.sleep(max(0.0, state["next"] - time.time()))

    threading.Thread(target=reader, daemon=True).start()
    import shutil
    top, last = 0, None
    while True:
        key = _readKey()
        if key == "quit":
            return EXIT_DONE
        if key:
            top += key
        status = "reading..." if state["busy"] else f"next read in {max(0, state['next'] - time.time()):.0f}s"
        now = (state["text"], status + state["note"], top, tuple(shutil.get_terminal_size((120, 40))))
        if now != last:  # draw only when something changed: no flicker
            top = _drawInPlace(state["text"], status + state["note"], top)
            last = (state["text"], status + state["note"], top, now[3])
        time.sleep(0.1)


def runOpen(args):
    """Let the machines start val (then test) of the groups: the user has looked at their v2t3 results."""
    for group in args.group:
        created = pushRef(f"{prefix()}/{group}/val/go", json.dumps({"by": os.environ.get("G25_HOST", "user"),
                                                                    "time": int(time.time())}))
        print(f"{group}: val {'opened' if created else 'was already open'}", flush=True)
    return EXIT_DONE


def pickBeaters(per, src, n_files, invalid=(), min_share=0.8):
    """Configs that ran only in valx, with a valid result, that beat the best config of the original val. Both are
    compared on the val files the config ran (at least `min_share` of the val files; the last files of a group may
    still be running). per = {config: {file: (n, n_max)}}, src = {config: set of tiers}.
    Returns [(Σn/Σn_max of the config on those files, config)], best first."""
    def ratio(c, files):
        return sum(per[c][f][0] for f in files) / sum(per[c][f][1] for f in files)
    original = [c for c in per if "val" in src[c]]
    if not original:
        return []
    found = []
    for c in per:
        if "val" in src[c] or c in invalid or len(per[c]) < min_share * n_files:
            continue
        files = [f for f in per[c] if all(f in per[o] for o in original)]
        if not files:
            continue
        top = max(ratio(o, files) for o in original)
        if ratio(c, files) > top:
            found.append((ratio(c, files), c))
    return sorted(found, reverse=True)


def runPlanTestv(args):
    """Write configs_testv.json + files_testv.txt of every group: the valx configs that beat the best config of the
    original val (read from the collected CSVs `queue_<group>_val.csv` and `queue_<group>_valx.csv`)."""
    for group in QUEUE_GROUPS:
        per, src, invalid = {}, {}, set()
        for root in args.results:
            for tier in ("val", "valx"):
                for path in Path(root).rglob(f"queue_{group}_{tier}.csv"):
                    with open(path, encoding="utf-8") as fh:
                        for r in csv.DictReader(fh):
                            per.setdefault(r["config_id"], {})[r["file"]] = (int(r["n"]), int(r["n_max"]))
                            src.setdefault(r["config_id"], set()).add(tier)
                            if r.get("valid") not in ("True", "true", "1"):
                                invalid.add(r["config_id"])
        n_files = len(rg.filesPath(group, "val").read_text(encoding="utf-8").split())
        found = pickBeaters(per, src, n_files, invalid)
        if not found:
            print(f"{group}: no valx config beats the original val")
            for path in (rg.configPath(group, "testv"), rg.filesPath(group, "testv")):
                path.unlink(missing_ok=True)
            continue
        known = rg.allKnownConfigs(group)
        configs = [dict(known[c], why=f"valx {r:.4f} beats the original val") for r, c in found]
        rg.writeConfigs(group, "testv", configs)
        rg.filesPath(group, "testv").write_text(rg.filesPath(group, "test").read_text(encoding="utf-8"), encoding="utf-8")
    return EXIT_DONE


def runPlanValx(args):
    """Write configs_valx.json + files_valx.txt of every queue group: the v2t0 configs with delta >= 0 (sum n minus
    g25's on the same files, over sum n_max) that the val pick does not hold yet."""
    queue = Queue(ALL_TIERS)
    board = queue.board(fresh=True)
    for group in QUEUE_GROUPS:
        rows = queue.doneRows(group, "v2t0", board)
        per = {}
        for r in rows:
            per.setdefault(r["config_id"], {})[r["file"]] = r
        base = per.get(f"{group}-g25", {})
        in_val = {c["id"] for c in (queue.configs(group, "val", board) or [])}
        if (group, "val") not in board.picks:
            print(f"{group}: val not picked yet: no config left out for val (run this again after the pick)")
        known = {c["id"]: c for c in rg.loadConfigs(group, "v2t0")}
        chosen = []
        for cid, files in per.items():
            common = [f for f in files if f in base]
            n_max = sum(int(files[f]["n_max"]) for f in common)
            if cid == f"{group}-g25" or cid in in_val or not n_max:
                continue
            delta = (sum(int(files[f]["n"]) for f in common) - sum(int(base[f]["n"]) for f in common)) / n_max
            if delta >= 0:
                chosen.append((delta, cid))
        configs = [dict(known[cid], why=f"v2t0 delta {d:+.4f}") for d, cid in sorted(chosen, reverse=True)]
        rg.writeConfigs(group, "valx", configs)
        rg.filesPath(group, "valx").write_text(rg.filesPath(group, "val").read_text(encoding="utf-8"), encoding="utf-8")
    return EXIT_DONE


def runCollect(args):
    queue = Queue(ALL_TIERS)
    board = queue.board(fresh=True)
    extra = sorted({(g, t) for g, t in board.done if g not in QUEUE_GROUPS or t not in ALL_TIERS})  # plan jobs
    pairs = [(g, t) for g in QUEUE_GROUPS for t in ALL_TIERS] + extra
    for group, tier in pairs:
        if (not board.done.get((group, tier)) or (args.tiers and tier not in args.tiers)
                or (args.groups and group not in args.groups)):
            continue
        rows = queue.doneRows(group, tier, board)
        path = Path(args.out) / group / f"queue_{group}_{tier}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=CSV_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        print(f"{path}: {len(rows)} rows")
    return EXIT_DONE


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):  # Vietnamese notes / help on a cp1252 pipe: never crash on print
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="python -m tools.groups.tagqueue")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("work", help="take files from the queue until every group is done (or --max-hours)")
    p.add_argument("--home", choices=[*QUEUE_GROUPS, ""], default="", help="group run first ('' = always help)")
    p.add_argument("--slots", type=int, default=max(1, (os.cpu_count() or 2) // 2), help="tests at once")
    p.add_argument("--threads", type=int, default=2, help="NESTING_CPUS per test")
    p.add_argument("--time", type=float, default=TIME_LIMIT_S)
    p.add_argument("--max-hours", type=float, default=None, help="start no file that would end later than this")
    p.add_argument("--last", default="test", choices=ALL_TIERS, help="last tier of the queue (val waits for `open`)")
    p.add_argument("--out", default="results_queue", help="local copy of every row (CSV)")
    p.add_argument("--host", default=None)
    p.add_argument("--keep-awake", action="store_true", help="Windows: no sleep while running")
    p = sub.add_parser("status", help="the OVERALL part of `group` (with --exit-code: short table for workflows)")
    p.add_argument("--last", default="test", choices=ALL_TIERS, help="last tier shown (workflows pass their own)")
    p.add_argument("--exit-code", action="store_true", help="exit 10 while work is left (for scripts / workflows)")
    sub.add_parser("group", help="per group: stage, files done, machines on it now, files done per tier")
    p = sub.add_parser("machines", help="every machine: state, files running now, files done before")
    p.add_argument("--all", action="store_true", help="also machines stopped more than 1 h ago")
    p = sub.add_parser("collect", help="write every result of the queue as CSVs (for report / merge_group)")
    p.add_argument("--out", required=True)
    p.add_argument("--tiers", nargs="+", help="only these tiers (the others may be partly deleted)")
    p.add_argument("--groups", nargs="+", help="only these groups (e.g. raw)")
    p = sub.add_parser("watch", help="live screen of OVERALL + active machines, refreshed by itself")
    p.add_argument("--every", type=int, default=30, help="seconds between two reads")
    p.add_argument("--all", action="store_true", help="also list idle and lost machines")
    p.add_argument("--all-tiers", action="store_true", help="show every tier, not only testx / valx")
    p = sub.add_parser("plan-testv", help="configs of testv: valx configs that beat the best config of the original val")
    p.add_argument("--results", nargs="+", required=True, help="folders with the collected queue_<group>_val[x].csv")
    sub.add_parser("plan-valx", help="configs of valx: v2t0 configs of delta >= 0 that val did not run")
    p = sub.add_parser("open", help="open val (then test) of groups, after looking at their v2t3 results")
    p.add_argument("--group", nargs="+", required=True, choices=QUEUE_GROUPS)
    from tools.groups import plan as qp  # plan imports this module
    qp.addParser(sub)
    args = parser.parse_args(argv)
    args.argv = list(sys.argv[1:] if argv is None else argv)  # a code update starts the same command again
    commands = {"plan": qp.runPlan,
                "plan-testv": runPlanTestv, "plan-valx": runPlanValx, "open": runOpen, "work": runWork, "status": runStatus,
                "machines": runMachines, "group": runGroups, "collect": runCollect,
                "watch": runWatch}
    return commands[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
