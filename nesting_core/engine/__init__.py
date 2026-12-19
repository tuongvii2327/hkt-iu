"""Placement engines: one piece per call on top of a Layout."""

from .layout import Layout, Placement
from .scoring import SCORERS, HugScorer, bottomLeft
from .shapes import OrientedShape, ShapeCache

# Engine version: bump (003, 004, ...) whenever placement behaviour changes.
# 001 = NFP/BLF + bottom-left only; 002 = adds HugScorer; 003 = Layout.x_floor, bitmap sieve,
# multi-resolution search (options) and the dead-space term of HugScorer.
# Independent of strategy versions. (strip option wide_disks, off by default, changes nothing unless set: no bump.)
ENGINE_VERSION = "005"

__all__ = [
    "ENGINE_VERSION",
    "Layout",
    "Placement",
    "bottomLeft",
    "HugScorer",
    "SCORERS",
    "OrientedShape",
    "ShapeCache",
]
