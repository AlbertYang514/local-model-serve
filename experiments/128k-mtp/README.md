# 128K context + MTP speculative decoding on a 16 GB card

Status: **concluded for the current engine build (2026-12-08)**.

The original handover said "128K and MTP cannot coexist". That was true only for
the default parameters. With a smaller draft cache and a smaller draft ubatch the
pair now loads and serves a real 94K-token prompt. The remaining gap is speed:
**~67–69 tok/s at ~105K prompt tokens, not 100**.

## What is verified in this engine build

| Question | Answer | Where |
|---|---|---|
| Does the draft (MTP) context inherit the main KV type? | **No.** Draft KV defaults to F16. | `common/speculative.cpp:3189`, `common/common.h:345` |
| Can the draft KV type be changed? | Yes: `--spec-draft-type-k/-v` (`-ctkd/-ctvd`). | `common/arg.cpp:4173-4195` |
| Can the draft ubatch be shrunk independently? | Yes: `--spec-draft-n-ubatch N`, default 0 = inherit. | `common/arg.cpp`, `common/speculative.cpp:3194` |
| Can the draft experts live in RAM? | `--spec-draft-cpu-moe` exists, but on this in-checkpoint MTP it made **no measurable difference**. | measured |
| Can main MoE experts move to CPU? | Yes: `--n-cpu-moe N` / `-ot`. One layer frees only ~156 MiB and still crashed on decode. | measured |
| What is the FA kernel support? | Only `q4_0-q4_0`, `q8_0-q8_0`, `f16-f16`, `bf16-bf16`, `f8_e4m3-f8_e4m3`. A mixed `q8_0-q4_0` cache falls back to F16 conversion. | `ggml/CMakeLists.txt:208` |

## Exact failure with defaults

```
-c 131072 -ctk q8_0 -ctv q8_0 --spec-type draft-mtp --spec-draft-n-max 3
```

```
allocating 294.63 MiB on device 0: cudaMalloc failed: out of memory
failed to create MTP context
```

The failed allocation is the MTP compute buffer. See
[`docs/vram-breakdown.md`](../../docs/vram-breakdown.md) for the full component
table. The default is only about 300 MiB short, but "loads" is not enough: a
configuration that leaves less than ~500 MiB free crashes in the first decode
inside cuBLAS/CUDA-graph workspace allocation.

## Test matrix at 128K

All runs: Q2_K_XL, Qwen4-35B-A3B, single RTX 5060 Ti by UUID, `--parallel 1`,
`-fa on`, main ubatch default unless stated.

| Main KV | Draft KV | Draft ubatch | n-max | Load | First decode | VRAM (MiB) | 120K decode |
|---|---|---|---:|---|---|---:|---:|
| Q8/Q8 | F16 | default | 3 | **fail** | — | — | — |
| Q8/Q8 | Q8/Q8 | 64 | 3 | loads, `h_nextn` to host | **crash** | 15797 | — |
| Q8/Q4 | Q4/Q4 | 64 | 3 | ok | ok | 15765 (after probe) | 59.9 |
| Q8/Q4 | Q4/Q4 | 64 | 2 | ok | ok | — | **66.5** |
| Q8/Q4 | Q8/Q8 | 64 | 3 | ok | ok | 15745 (after probe) | 59.9 |
| Q8/Q4 | Q8/Q8 | 64 | 2 | ok | ok | ~15745 | **66.5 (median of 3)** |
| Q4/Q4 | Q8/Q8 | 64 | 2 | ok | ok | ~15265 | **69.3** |
| Q8/Q8 | Q4/Q4 | 64, main ubatch 128 | 2 | ok | ok | 15765 | 64.2 |
| Q8/Q4 | Q8/Q8 | 64 | 2, probabilistic | ok | ok | — | 68.4 |
| Q8/Q4 | Q8/Q8 | 64 | 1 | ok | ok | — | 59.7 |

`120K decode` is the sustained decode rate for 512 generated tokens after a
~105K-token prompt, measured from the SSE stream and confirmed by the server's
`eval time` line. It excludes prefill. MTP acceptance at n-max 2 is ~50%.

## What the measurements do and do not prove

Confirmed by measurement:

* Decode falls with context depth **both with and without MTP**: 91 → 49 tok/s
  (no spec) and 119 → 66.5 tok/s (MTP) from 8K to ~106K.
* The MTP speed-up ratio stays roughly 1.31–1.41× across that range, so MTP is
  not becoming disproportionately worse at depth.
* MTP acceptance is ~50% on neutral prose at ~106K and 71–78% on short/structured
  output. n-max 2 is the best long-context setting; 1/3/4 are slower.
* At ~106K, a no-spec token costs ~20.4 ms and a 3-token MTP verification pass
  costs ~29 ms and yields ~2 accepted tokens.

Not confirmed:

* The earlier statement "the bottleneck is draft acceptance" was based on that
  step arithmetic, not on CUDA profiling. Attention/indexer cost, KV reads, MoE
  expert reads, verifier overhead and scheduler behaviour have not been isolated.
  The fact that decode also degrades strongly with MTP off shows that a
  context-dependent cost exists independently of acceptance.
* Acceptance should therefore be described as **one contributing factor**, not a
  proven root cause. Establishing the split needs kernel-level profiling, which
  was not part of this phase.

## Reproducible command for the best 128K + MTP profile

```bash
export CUDA_VISIBLE_DEVICES=GPU-<your-5060-ti-uuid>
llama-server -m <Q2_K_XL split 1> -ngl 99 -fa on --parallel 1 \
  -c 131072 -ctk q8_0 -ctv q4_0 \
  --spec-type draft-mtp --spec-draft-n-max 2 \
  --spec-draft-type-k q8_0 --spec-draft-type-v q8_0 \
  --spec-draft-n-ubatch 64 \
  --host 127.0.0.1 --port 8000 --jinja --no-webui
```

This keeps Q8 for the main K cache and Q4 for V. Note the missing FA kernel for
`q8_0-q4_0`; an experimental rebuild with that kernel added exists outside the
production binary, but has not been validated enough to recommend.

The fastest measured 128K variant uses Q4/Q4 main KV (69.3 tok/s) and is the one
to use if KV quality is acceptable after a recall evaluation. The safest
quality-first variant keeps Q8/Q8 and pays a slower prefill with ubatch 128.

## Artifacts

* `docs/vram-breakdown.md` — per-buffer accounting and the OOM analysis.
* `bench/results/tp-exp-*.json` — raw throughput runs.
* `bench/results/cap-exp-*.json` — long-context recall runs (all passed at 120K
  characters / ~94K prompt tokens).
