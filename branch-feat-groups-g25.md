# Nhánh `feat/groups-g25`

Tinh chỉnh tham số g25 (chiến lược `strip`) riêng cho 4 nhóm dữ liệu của bộ HKT Limits 10K: mixed, irregular, max_mixed, tangent. Sửa solver chỉ bằng tùy chọn tắt / bật, mặc định giữ hành vi cũ (mã engine 003, strip 009 không đổi): `wide_disks` (tangent), `greedy_start` (strip), `fallback` của worker (irregular). Còn lại: dữ liệu, công cụ chạy và workflow.

## Kế hoạch v2 (16/12)

Cấp `v2t0` (1/5 train, cấu hình theo phân tích hình học: `configs.v2T0`), `v2t1` (1/4), `v2t2` (1/3), rời nhau; `v2t3` toàn train với g25 + 3; `val` chọn 3 (người dùng 16/12 22:24); `test` một lần (g25 + 3). `run_group plan2` ghi danh sách file và cấu hình v2t0; `advance` giữ 8 → 5 → 3 → 3 → 3 (`pickTop`); `auto` mặc định chạy v2. `--reverse` / `G25_REVERSE=1` / `"reverse": true` trong `actions_run.json`: máy phụ chạy từ cuối danh sách. Log có dòng `CSV|` (đủ một dòng kết quả) để dựng lại CSV khi không tải được file (`log_to_csv`). `report.py` gom mọi CSV / log dưới một thư mục ra một file Markdown 4 nhóm. Tangent: không dò (n ≤ 3 vì 4 đĩa cần 6003 mm), chỉ val + test.

Hàng đợi tag chung (16/12, `tools/groups/tagqueue.py`, test `tests/test_tagqueue.py`): việc = một file của một cấp với mọi cấu hình của cấp đó; khóa = tag `gq/<nhóm>/<cấp>/c/<file>/a<k>` tạo bằng `git push` (từ chối tag đã có), kết quả = tag `gq/<nhóm>/<cấp>/d/<file>` trỏ tới blob JSON chứa các dòng CSV, cấu hình cấp sau = tag `gq/<nhóm>/<cấp>/p` do máy đầu tiên thấy cấp trước xong ghi (luật `pickTop`, `V2_KEEP`). Mỗi máy chạy nhóm nhà (`--home`) tới hết cấp cuối rồi giúp nhóm còn nhiều file nhất. Lệnh: `work`, `status`, `machines` (máy còn sống, số tiến trình đang chạy theo nền tảng / nhóm; mỗi máy ghi đè tag nhịp `gq/_m/<máy>` lúc bắt đầu, mỗi 5 phút, lúc dừng; quá 17 phút không báo = mất), `collect`. `start.sh <nhóm> queue`, Actions `"tier": "queue"` (`group-queue.yml`, tối đa 4 vòng). Đã chạy thử thật trên GitHub với tiền tố `gqtest` (3 nhóm × 2 cấp × 1 file, mỗi file đúng một lần), rồi xóa tag thử. Bỏ chuỗi tự qua cấp `group-advance.yml` (thay bằng hàng đợi). Giữ: chia file có trọng số `--shard i,j/K`, `"slots": "auto"` (vCPU / 2).

Đã kiểm: `pytest tests/test_groups.py` 12 đạt, `ruff` sạch, `actionlint` sạch, `report` chạy trên kết quả v1. Chưa kiểm: sửa treo irregular qua worker (chỉ chạy `strip` riêng: 5 bộ thay vì 0), 2 slot mỗi máy Actions, bộ test đầy đủ (máy đang bận).

## Có gì

| Đường dẫn | Vai trò |
|---|---|
| `data/groups-10000/<nhóm>/` | 3400 file của 4 nhóm (train / val / test) + `index_<nhóm>.csv` |
| `configs/groups/<nhóm>/files_<cấp>.txt` | danh sách file từng cấp: t0 (20, nằm trong t1), t1 (60; tangent 35), t2 (200, không trùng t1), t3 (toàn train), val, test. Chọn bằng seed cố định, phân tầng theo số mảnh |
| `configs/groups/<nhóm>/configs_<cấp>.json` | cấu hình từng cấp: t0 = g25 + g25 chạy lại (seed 1, đo nhiễu); t1 = g25 + đổi từng tham số (`s..`) + dò chung nhiều tham số (`j..`, Halton có xáo chữ số) |
| `tools/groups/configs.py` | không gian tham số, g25, sinh cấu hình đơn lẻ / dò chung / lân cận |
| `tools/groups/{mixed,irregular,max_mixed,tangent}.py` | không gian riêng, cấu hình đơn lẻ, cỡ mẫu từng nhóm |
| `tools/groups/common.py` | chọn mẫu, chạy 1 test (tiến trình con, giới hạn cứng 110 s, 2 luồng qua `NESTING_CPUS`, checker), ghi CSV |
| `tools/groups/run_group.py` | `plan`, `run`, `neighbours`, `pick`, `status` |
| `tools/groups/merge_group.py` | gộp CSV mọi máy: bảng so với g25 (cùng file) + 5 chỉ số × mean / min / max / median / q1 / q3 |
| `tools/groups/supervise.sh`, `supervise.ps1` | chạy liên tục tới khi xong (GCP, Codespaces, local), tự chạy lại khi chết |
| `.github/workflows/group.yml` | chạy trên Actions từ **mọi nhánh**: đẩy (push) thay đổi `configs/groups/actions_run.json` lên nhánh là chạy, không cần có trên `main`; hoặc `gh workflow run --ref <nhánh>` (cách này cần file có trên `main`). Tối đa 4 lượt ≤ 5,4 giờ nối nhau trong cùng một run; kết quả là artifact |
| `.github/workflows/group-round.yml` | một lượt (gọi từ `group.yml`): mỗi máy lấy CSV lượt trước của shard mình, chạy, tải CSV lên lại |
| `tests/test_groups.py` | chọn mẫu, sinh cấu hình, gộp thống kê |

## Cách dùng nhanh

```bash
uv run python -m tools.groups.run_group run --group mixed --tier t1 --shard 0/1 --slots 6 --out results_g25
uv run python -m tools.groups.run_group status --group mixed --tier t1 --out results_g25
uv run python -m tools.groups.merge_group --group mixed --tier t1 --dir results_g25
uv run python -m tools.groups.run_group neighbours --group mixed --tier t2 --from mixed-t1-j07 mixed-t1-s03
uv run python -m tools.groups.run_group pick --group mixed --tier t3 --ids mixed-t2-t1-j07-n03
```

CSV: một dòng mỗi test, cột `group, tier, config_id, file, n, n_max, area_ratio, WA, valid, time_s, threads, host, git_commit, strategy, strategy_version, engine_version`; tên file kết thúc `_e<engine>_s<strategy>`. Chạy lại bỏ qua mọi (cấu hình, file) đã có trong thư mục `--out`.

## Đã kiểm (15/12/2026)

- `uv run pytest`: 144 test đạt; `ruff check` sạch.
- Chạy thử mixed t0, 3 file × 2 cấu hình, 30 s, 3 slot: CSV đủ cột, checker hợp lệ; chạy lại bỏ qua đúng 3 đơn vị đã xong; `merge_group` in đủ bảng.
- **Tangent: g25 ra n = 0** (3/3 file thử). Engine sparrow vẽ hình tròn bằng đa giác ngoại tiếp (`engine/sparrow.py`, `r / cos(π / CIRCLE_SIDES)`), nên đĩa r = 750 rộng hơn 1500 mm và sparrow báo "could not construct an initial placement"; greedy B dự phòng cũng ra 0. Tắt `prebuffer` không đỡ. Cần sửa engine (đổi mã engine) trước khi dò tham số cho tangent.

## Chạy trên Actions từ nhánh này

Tạo hoặc sửa `configs/groups/actions_run.json` rồi commit + push lên nhánh; mỗi lần đẩy thay đổi file này là một run mới:

```json
{"group": "mixed", "tier": "t1", "machines": 40, "slots": 1, "max_hours": 5.4}
```

Lấy kết quả: `gh run download <run id> -R tuongvii2327/hkt-iu -p "g25-mixed-t1-*" -D results_g25/actions`, rồi `merge_group --dir results_g25`. Artifact lượt sau đã gồm CSV các lượt trước; `merge_group` bỏ dòng trùng.

## Đã kiểm thêm (15/12/2026 23:45)

- Chạy thử irregular và max_mixed, 2 file × 4 cấu hình T1 (đơn lẻ + dò chung), 20 s: chạy đúng, checker hợp lệ. Irregular ra 0 ở 20 s (quá ngắn cho đa giác 256 đỉnh); cùng file với g25 ở 110 s ra n = 11/15.
- YAML hai workflow đọc được; chưa chạy thật trên GitHub (Actions của `hkt-iu` cần được bật).

## Chưa làm

- Bật Actions trên `hkt-iu` (Settings → Actions).
- Notebook Kaggle và hướng dẫn chạy từng nơi (phase P3).
- Sửa engine để tangent đặt được đĩa r = 750 (chờ người dùng quyết).

## 7 nhóm còn lại (17/12)

Thêm dữ liệu `data/groups-10000/{garment,concave,circles,long,max_polygon,max_vertices,oversize}` (copy từ HKT Limits 10K v1), danh sách file v2 (`run_group plan2`) và cấu hình T0 (`configs.v2T0` → `_v2Other`): mức đoán đầu `START` theo thử nghiệm (pilot 4 file / nhóm), `FIX` (tắt greedy) cho max_polygon / max_vertices (256 đỉnh, g25 treo ra n = 0), `ROTATION` (long chỉ xoay tự do: g25 lỗi "could not construct an initial placement" vì mảnh dài nằm xiên; circles không lưới góc vì toàn đĩa), thêm tùy chọn riêng (pairs, nc, simpl, noimp, fill, small). oversize như tangent: không dò (n = 0 vì đĩa đường kính 1502 > 1500), chỉ g25 val + test. `QUEUE_GROUPS` có thêm 6 nhóm; test mới `test_v2_t0_configs_of_the_7_other_groups`. 164 test đạt, `ruff` sạch.

## Dữ liệu đổi tên (18/12)

- `data/groups/` đổi tên thành `data/groups-10000/` (bộ 10 000 file); `GROUPS_DIR` trong `tools/groups/common.py` trỏ tới tên mới. `configs/groups/` (danh sách file, cấu hình) giữ nguyên.
- Thêm `data/crescent-3000/`: 131 file của G3000 (`data/gen`) có mảnh lưỡi liềm (89 hoặc 96 đỉnh, độ lồi 0,417) giống raw; xem `README.md` trong thư mục.

## Hàng đợi ưu tiên theo kế hoạch (18/12)

- `tools/groups/plan.py`: kế hoạch ở tag `gq/_plan` (JSON): danh sách việc có thứ tự (id, nhóm, cấp, kind `fixed` / `ladder`, bật/tắt, mẫu đường dẫn danh sách file / cấu hình / dữ liệu, time, threads, gate, cancel, ghi chú) và `code_rev`. Máy lấy file của việc BẬT, SẴN SÀNG, đứng đầu; việc tắt không nhận file mới (`--cancel`: trả khóa file đang chạy); `code_rev` mới thì máy chạy hết file dở, fast-forward, `uv sync`, tự chạy lại cùng tham số. Không có kế hoạch thì chạy chính sách cũ.
- Lệnh: `tagqueue plan show | enable | disable [--cancel] | move --to N | add | remove | set-rev | load`. `status --exit-code`, `group`, `watch`, `collect` đọc kế hoạch.
- Kế hoạch đầu: `configs/groups/plan_start.json` (testv, tangent tắt, crescent + notch kiểu ladder, g25 trên 1000 file raw: `configs/groups/raw/`).
- Đã kiểm: `tests/test_plan.py` (thứ tự, tắt, chưa sẵn sàng, ladder pick, cancel, tự cập nhật, lệnh plan); chạy thử thật với tiền tố `gqtest`, 3 worker (kết quả trong `.context/1.plan/3.3.g25-13-nhom.md`, phía Claude).

- 2026-12-18: `group-queue.yml` reads secret `G25_TOKEN` (fallback `GITHUB_TOKEN`) and optional repo variable `G25_HOST_TAG` (machine name `gh_<tag>_q<round>_<slot>`), so a fork run by another account can join the queue of `tuongvii2327/hkt-iu`. Guide: `.context/09-huong-dan-fork-chay-phu.md` in the private root.

## Hai nhóm mới crescent và notch (18/12)

- `tools/groups/newgroups.py` (`gen`, `lists`, `check`): sinh 1000 crescent và 600 notch (70/15/15) vào `data/groups-10000/<nhóm>/`, danh sách file `configs/groups/<nhóm>/files_{v2t0,v2t1,v2t2,v2t3,val,test}.txt` (1/5, 1/4, 1/3 train rời nhau, toàn train). Bộ sinh panel của garment (bản `tien`, `tools/gen/hkt10k/limits10k.py`) cộng mảnh nguyên bản lấy từ raw; chi tiết ở docstring và `data/groups-10000/README.md`.
- Kiểm: `tests/test_newgroups.py`; báo cáo so với raw `data/groups-10000/new-groups-check.md`.
- Chưa có `configs/groups/<nhóm>/configs_v2t0.json` (chặng C): việc `new-groups` của kế hoạch chờ file này mới chạy.

## Dò sâu trên 1000 file raw (19/12)

- strip s010: `search="bisect"` (chia đôi n giữa ⌊start_ratio·n_max⌋−1 và n_max) và `warm=True` (thử lại n hỏng thì chạy tiếp từ lời giải spyrrow cũ, `initial_solution`). Mặc định giữ cách chạy cũ.
- strip s011: `cut=True` (`cut_ratio` 0.9, `cut_first` 0.6, `cut_mode` mark / right): xếp ⌊0,9·n_max⌋ bộ; nếu dài quá vải thì bỏ mảnh của 1 bộ khỏi lời giải và cho sparrow chạy tiếp từ phần còn lại (n − 1). Cần bản phụ `vendor/spyrrow_cut` (spyrrow 0.10.0 cho phép tạo lời giải bằng tay, đổi tên module; wheel win / linux x86_64 / linux aarch64, CPython 3.12), nạp qua `nesting_core/engine/spyrrow_cut.py` chỉ khi bật `cut`.
- Kiểm: `tests/test_spyrrow_cut.py`; chạy thử set_000000 / set_000004 (60 s, 2 CPU): cut-right 29 / 13.
- Cấu hình hàng đợi: `configs/groups/raw/configs_{s1a,s1b,s2,s3,s4}.json` (nửa A raw, 495 file).

### Cut theo diện tích R (s6, 19/12, [s012])
- `cut_drop="area"`: xếp floor(r·n_max) bộ trong `cut_first`=0,8 thời gian; nếu dài hơn L: R = chồng lấp (Σ diện tích − diện tích hợp) + diện tích phần mảnh chìa ra ngoài vải; bỏ ceil(R / A_set) bộ một lần (right/mark), xếp tiếp warm với toàn bộ thời gian còn lại, cuối cùng chỉ giữ các bộ nằm trọn trong vải.
- Tier s6 (495 file nửa A): g25, area-right r85/r90/r80, area-mark r85.

### Sparrow nhanh hơn + hold (s10, 19/12, [e004 s013])
- Chẩn đoán 40 file (sr86-t6): lần thử n+1 cuối thường chỉ dài hơn vải 0–4 %; ~10 % thời gian phí vào lần lùi về n−1. Sparrow còn nén tiếp được ở 100 s → bị giới hạn bởi thời gian.
- spyrrow PyPI build không LTO, CPU gốc. Bản phụ `spyrrow_cut 0.10.0+cut2`: LTO + bản x86-64-v3 (AVX2) cho CPU hỗ trợ: cùng khối lượng việc, CPU time ≈ 0,6 lần PyPI.
- Strip: `fast=True` dùng bản này; `hold=h`: n thất bại mà dài ≤ (1+h)·L thì nén tiếp n đó (warm) thay vì lùi n−1.
- Tier s10 (nửa A): sr86-t6, fast, hold3, fast-hold3, fast-hold6.

## s12: climb (engine 005, strip 014) – 19/12

Ceiling test (`_drafts/raw80/ceiling.py`): with ~3x the time at exactly best n + 1, 5/12 sample files fit one
more set, so the time lost per pack is the lever. Two changes:
- spyrrow_cut cut3: `StripPackingConfig(target_width=...)` stops the run as soon as a feasible strip is that narrow.
- strip `climb=True` (needs `fast`): a pack stops as soon as n fits L; n + 1 starts from that layout plus one set in
  columns right of it (`_addOneSet`) with all the time left; a failed n drops the right-most set and tries n - 1 with
  `climb_first` of the time left.
Tier s12 (half A): fast (s11a baseline again), climb, climb-f30, climb-f55, climb-sr83, climb-ex95.
