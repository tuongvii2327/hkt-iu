# spyrrow_cut

A side build of spyrrow 0.10.0 (MIT, https://github.com/PaulDL-RS/spyrrow, sdist from PyPI, sha256
464964c0f3532857f36b06ecd606a8bd98035e749e5352fe4b399b3e492e9179), used by the strip options `cut` and `fast`.

Changes (`*.patch`, diff -u against the sdist), version `0.10.0+cut3`:
- `StripPackingSolution(width, placed_items)` and `PlacedItem(id, translation, rotation, reflected=False)` can be
  built by hand, so a solution can lose (or gain) the pieces of one set and still be a warm start.
- `StripPackingConfig(target_width=...)`: the run stops as soon as a feasible solution is at most that wide (no time
  spent compressing below a known goal; used by the strip option `climb`). `src/terminator.rs` reads the flag.
- The module is renamed `spyrrow_cut` so it never replaces the normal `spyrrow`.
- Release profile with link-time optimization (`lto = "fat"`, `codegen-units = 1`); the PyPI wheel has none.
- Feature `simd` passes sparrow's `simd` feature through (nightly Rust only; not used in the wheels here).

Wheels (CPython 3.12):
- here: win_amd64, manylinux x86_64, manylinux aarch64, generic CPU level;
- `x86_64_v3/`: win_amd64 and manylinux x86_64 built with `-C target-cpu=x86-64-v3` (AVX2, FMA, BMI2). Loaded only
  when the CPU has those instructions (`cpuIsV3` in `nesting_core/engine/spyrrow_cut.py`); env
  `NESTING_SPARROW_GENERIC=1` forces the generic wheel.

Speed (same instance, seed and evaluation budget, so the same result; CPU time, 3 rounds, 19/12): the x86-64-v3 wheel
does the work in about 0.6x the time of the PyPI spyrrow wheel, the generic LTO wheel in about 0.85x.

Build again (Windows, rustup + MSVC; the Linux wheels with maturin + ziglang, zig.exe on PATH):

    maturin build --release -i python3.12
    maturin build --release -i python3.12 --target x86_64-unknown-linux-gnu --zig
    maturin build --release -i python3.12 --target aarch64-unknown-linux-gnu --zig
    # x86_64_v3: the same two x86_64 commands with RUSTFLAGS="-C target-cpu=x86-64-v3"
