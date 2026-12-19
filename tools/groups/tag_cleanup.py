"""List the queue result tags (<P>/<group>/<tier>/d/<file stem>) whose rows are in the collected CSVs, for the
workflow delete-tags.yml. A tier is listed only when no ON job of the plan uses it (else machines would run it again).

    uv run python -m tools.groups.tagqueue collect --out ../ketqua_g25/queue-all
    uv run python -m tools.groups.tag_cleanup --collected ../ketqua_g25/queue-all --skip raw/s10 raw/t150
"""

import argparse
import csv
import subprocess
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "configs" / "groups" / "tag_cleanup" / "tags_to_delete.txt"


def remoteDataTags(prefix="gq"):
    """[(group, tier, stem)] of every result tag on origin."""
    out = subprocess.run(["git", "ls-remote", "origin", f"refs/tags/{prefix}/*"], capture_output=True, text=True,
                         check=True).stdout
    tags = []
    for line in out.splitlines():
        parts = line.split("\t")[1][len("refs/tags/"):].split("/")
        if len(parts) == 5 and parts[3] == "d":
            tags.append((parts[1], parts[2], parts[4]))
    return tags


def collectedFiles(folder):
    """{(group, tier): set of file stems with at least one row} from queue_<group>_<tier>.csv files."""
    done = {}
    for path in Path(folder).glob("*/queue_*.csv"):
        with open(path, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row.get("n") not in (None, ""):
                    done.setdefault((row["group"], row["tier"]), set()).add(Path(row["file"]).stem)
    return done


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m tools.groups.tag_cleanup")
    parser.add_argument("--collected", required=True, help="folder written by tagqueue collect")
    parser.add_argument("--skip", nargs="*", default=[], help="group/tier kept (jobs still running)")
    parser.add_argument("--prefix", default="gq")
    args = parser.parse_args(argv)
    done = collectedFiles(args.collected)
    names, missing = [], {}
    for group, tier, stem in remoteDataTags(args.prefix):
        if f"{group}/{tier}" in args.skip:
            continue
        if stem in done.get((group, tier), set()):
            names.append(f"{args.prefix}/{group}/{tier}/d/{stem}")
        else:
            missing[(group, tier)] = missing.get((group, tier), 0) + 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(n + "\n" for n in sorted(names)), encoding="utf-8")
    print(f"{len(names)} tags listed in {OUT}")
    for key, count in sorted(missing.items()):
        print(f"not collected (kept): {key[0]}/{key[1]}: {count}")


if __name__ == "__main__":
    main()
