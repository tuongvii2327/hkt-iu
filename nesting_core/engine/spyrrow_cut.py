"""Load the side build `spyrrow_cut` (vendor/spyrrow_cut, see its README): spyrrow 0.10.0 whose solutions can be
built by hand. Only the strip option `cut` uses it; the normal `spyrrow` stays as it is."""

import os
import platform
import sys
import tempfile
import zipfile
from pathlib import Path

VENDOR_DIR = Path(__file__).resolve().parents[2] / "vendor" / "spyrrow_cut"
WHEEL_TAGS = {  # (sys.platform, machine) -> part of the wheel name
    ("win32", "amd64"): "win_amd64",
    ("linux", "x86_64"): "manylinux_2_17_x86_64",
    ("linux", "aarch64"): "manylinux_2_17_aarch64",
}


def _wheel():
    tag = WHEEL_TAGS.get((sys.platform, platform.machine().lower()))
    if tag is None or sys.version_info[:2] != (3, 12):
        raise RuntimeError(f"spyrrow_cut: no wheel for {sys.platform} {platform.machine()} python {sys.version_info[:2]}")
    for path in sorted(VENDOR_DIR.glob("spyrrow_cut-*.whl")):
        if tag in path.name:
            return path
    raise RuntimeError(f"spyrrow_cut: wheel {tag} missing in {VENDOR_DIR}")


def load():
    """The spyrrow_cut module (unpacked once per wheel into the temp folder)."""
    if "spyrrow_cut" in sys.modules:
        return sys.modules["spyrrow_cut"]
    wheel = _wheel()
    target = Path(tempfile.gettempdir()) / f"spyrrow_cut_{wheel.stem}_{wheel.stat().st_size}"
    if not (target / "spyrrow_cut").exists():
        tmp = Path(tempfile.mkdtemp(prefix="spyrrow_cut_", dir=tempfile.gettempdir()))
        with zipfile.ZipFile(wheel) as zf:
            zf.extractall(tmp)
        try:
            os.replace(tmp, target)  # another process may have done it first: keep theirs
        except OSError:
            pass
    sys.path.insert(0, str(target))
    import spyrrow_cut

    return spyrrow_cut
