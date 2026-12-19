# spyrrow_cut

A side build of spyrrow 0.10.0 (MIT, https://github.com/PaulDL-RS/spyrrow, sdist from PyPI, sha256
464964c0f3532857f36b06ecd606a8bd98035e749e5352fe4b399b3e492e9179) for one test only: the strip option `cut`.

Change: `StripPackingSolution(width, placed_items)` and `PlacedItem(id, translation, rotation, reflected=False)` can be
built by hand, so a solution can lose the pieces of one set and still be a warm start (`initial_solution`) of the
instance with one set less. The module is renamed `spyrrow_cut` so it never replaces the normal `spyrrow`.
The patches are `*.patch` (diff -u against the sdist).

Wheels (CPython 3.12): win_amd64, manylinux x86_64, manylinux aarch64. `nesting_core/engine/spyrrow_cut.py` unpacks
the one that fits the machine into the temp folder and imports it, only when a config sets `cut`.

Build again (Windows, rustup + MSVC; the Linux wheels with maturin + ziglang, zig.exe on PATH):

    maturin build --release -i python3.12
    maturin build --release -i python3.12 --target x86_64-unknown-linux-gnu --zig
    maturin build --release -i python3.12 --target aarch64-unknown-linux-gnu --zig
