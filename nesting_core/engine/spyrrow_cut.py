"""Load the side build `spyrrow_cut` (vendor/spyrrow_cut, see its README): spyrrow 0.10.0 whose solutions can be
built by hand, compiled with link-time optimization; on x86_64 CPUs with AVX2 / FMA (x86-64-v3) a wheel built for
that level is used (vendor/spyrrow_cut/x86_64_v3), about 1.5-2x faster for the same work. Used by the strip options
`cut` and `fast`; the normal `spyrrow` stays as it is. Env NESTING_SPARROW_GENERIC=1 forces the generic wheel."""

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


V3_FLAGS = {"avx", "avx2", "bmi1", "bmi2", "fma", "f16c", "movbe", "abm"}  # x86-64-v3 (abm holds lzcnt)


def cpuIsV3():
    """True when this x86_64 CPU runs x86-64-v3 code (Linux: /proc/cpuinfo flags; Windows: AVX2 present)."""
    if platform.machine().lower() not in ("x86_64", "amd64") or os.environ.get("NESTING_SPARROW_GENERIC"):
        return False
    if sys.platform == "linux":
        try:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("flags"):
                    return V3_FLAGS <= set(line.split(":", 1)[1].split())
        except OSError:
            return False
        return False
    if sys.platform == "win32":
        import ctypes

        return bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(40))  # PF_AVX2_INSTRUCTIONS_AVAILABLE
    return False


def _wheel():
    tag = WHEEL_TAGS.get((sys.platform, platform.machine().lower()))
    if tag is None or sys.version_info[:2] != (3, 12):
        raise RuntimeError(f"spyrrow_cut: no wheel for {sys.platform} {platform.machine()} python {sys.version_info[:2]}")
    folders = [VENDOR_DIR / "x86_64_v3", VENDOR_DIR] if cpuIsV3() else [VENDOR_DIR]
    for path in [w for f in folders for w in sorted(f.glob("spyrrow_cut-*.whl"))]:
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
