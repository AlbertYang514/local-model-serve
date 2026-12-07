# VRAM breakdown — Q2_K_XL + MTP on a 16 GB RTX 5060 Ti

Measured on 2026-12-08 from the engine's own allocation log (`-lv 3` / `-v`,
`load_tensors`, `llama_kv_cache`, `llama_memory_recurrent`, `sched_reserve`,
`h_nextn_dev_alloc`) plus `nvidia-smi`. This is not a single total number: every
component below is a separate allocator line.

Engine: llama.cpp `1.1.1-dev`, upstream commit
`aace1f59402c58ada651eb08b736b2edaac597d0` (identified by file-hash match, see
`third_party/README.md`). GPU pinned by full UUID; the second card stayed at
18 MiB for every run.

## Per-component table (MiB)

| Component | 64K no spec | 64K + MTP | 128K no spec | 128K + MTP | Source line |
|---|---:|---:|---:|---:|---|
| Main weights, `CUDA0 model buffer` | 12348.21 | 12812.46 | 12348.21 | 12812.46 | `load_tensors` |
| Main K cache (Q8_0) | 340.00 | 340.00 | 680.00 | 680.00 | `llama_kv_cache: size` |
| Main V cache (Q8_0) | 340.00 | 340.00 | 680.00 | 680.00 | `llama_kv_cache: size` |
| Indexer K cache (QSA sparse attention) | 170.00 | 170.00 | 340.00 | 340.00 | second `llama_kv_cache` |
| Gated-DeltaNet recurrent state | 63.09 | 69.81 | 63.09 | 69.81 | `llama_memory_recurrent` |
| Rotation buffers | 5.16 | 5.16 | 5.16 | 5.16 | `init_rotation` |
| Main compute buffer (CUDA0) | 313.02 | 313.02 | 571.20 | 571.20 | `sched_reserve` |
| Output buffer | 0.95 | 0.95 | 0.95 | 0.95 | `llama_context` |
| MTP weights (in main model buffer) | — | included above | — | included above | `blk.40.nextn.*` |
| MTP K cache (F16 default) | — | 128.00 | — | 256.00 | draft `llama_kv_cache` |
| MTP V cache (F16 default) | — | 32.00 | — | 64.00 | draft `llama_kv_cache` |
| MTP compute buffer | — | 173.57 | — | **294.63 (fails)** | draft `sched_reserve` |
| `h_nextn` device buffer | — | 64.03 | — | 64.03 (not reached) | `h_nextn_dev_alloc` |
| **Measured `nvidia-smi` used** | **13761** | **14629** | **14869** | load aborts | — |
| Residual (CUDA runtime/context, graphs, allocator) | 180.6 | 179.6 | 180.4 | — | measured − sum |

The ~180 MiB residual is consistent across successful runs. It is CUDA runtime /
context / graph-executable overhead, not a model tensor.

MTP weights add **464.25 MiB** (12812.46 − 12348.21). The MTP draft KV is **F16
and does not inherit `-ctk/-ctv`**.

## What scales with context

* Main K + V: **+680 MiB per 64K** (Q8_0). **+340 MiB per 64K** with Q4_0.
* Indexer K: **+170 MiB per 64K** at the inherited cache type.
* Main compute buffer: **+258 MiB** from 64K to 128K (313.02 → 571.20).
* MTP K/V: **+160 MiB** from 64K to 128K (F16), **+80 MiB** at Q8_0.
* MTP compute buffer: **+121 MiB** from 64K to 128K at the default ubatch (173.57 →
  294.63). This is the allocation that fails first.
* Recurrent state, rotation, output: **constant**.
* Weights: constant.

## Why 128K + MTP fails with defaults

With `-c 131072`, Q8_0 main KV and MTP defaults, the engine loads all of the main
model, the 128K KV, and then aborts at:

```
ggml_backend_cuda_buffer_type_alloc_buffer: allocating 294.63 MiB on device 0:
cudaMalloc failed: out of memory
failed to create MTP context
```

So the *last* allocation is the MTP compute buffer, but the cause is the total
budget: weights + 128K KV + main compute already consume the card. The default
configuration is within roughly **300 MiB** of fitting, and a naive fix that only
shrinks the draft KV still leaves so little free VRAM that the first decode fails
in cuBLAS/CUDA-graph workspace allocation.

Other measured facts at 128K:

| Variant | Load | First decode | VRAM |
|---|---|---|---|
| Main KV Q8/Q8, draft F16, default ubatch | fails at draft compute | — | — |
| Main KV Q8/Q8, draft Q8, draft ubatch 64 | loads; `h_nextn` falls back to host | **CUDA error: resource allocation failed** | 15797 |
| Main KV Q8/Q4, draft Q4, main ubatch 128 | works | works | 15765 |
| Main KV Q4/Q4, draft Q8, draft ubatch 64 | works | works | 15265 |
| Main KV Q8/V4, draft Q8, draft ubatch 64 | works | works | 15745 |

A stable 128K + MTP configuration therefore needs about **0.5–0.7 GiB of free VRAM
after load**, not just a successful model load.

## Why mixed Q8-K / Q4-V is slower than expected

The default build compiles FlashAttention vector kernels only for
`q4_0-q4_0`, `q8_0-q8_0`, `f16-f16`, `bf16-bf16`, `f8_e4m3-f8_e4m3`
(`ggml/CMakeLists.txt:208`). A mixed `q8_0-q4_0` cache logs:

```
no FlashAttention vector kernel compiled for K/V types q8_0-q4_0,
converting K and V to f16 instead (slow)
```

An experimental rebuild that adds `q8_0-q4_0` to `GGML_CUDA_FA_QUANTS` is kept
outside the production binary; it removes this conversion. Do not deploy it until
it has the same long-context tests as the current binary.

## Levers that do and do not work

| Lever | Measured effect | Verdict |
|---|---|---|
| Draft KV F16 → Q8_0 | −160 MiB at 128K | works, but not enough alone |
| Draft KV → Q4_0 | −240 MiB at 128K | works, lower draft acceptance |
| `--spec-draft-n-ubatch 64` | −9 MiB compute, lower draft batch | works, small saving |
| `--spec-draft-cpu-moe` | no measurable change for in-checkpoint MTP | does not help here |
| `--n-cpu-moe 1` | −156 MiB, still crashes on decode | not enough alone |
| Main KV Q8 → Q4 (both) | −850 MiB at 128K | works, quality trade-off; keep Q4/Q4 (fast FA) |
| Main `--ubatch-size 128` | −258 MiB compute | works; prefill drops from ~2300 to ~1530 tok/s |
| Main weights Q2_K_XL → IQ2_S | −1.1 GB | viable but lower measured quality; not default |
| MTP n-max 4 | lower acceptance, slower | rejected |
| MTP n-max 2 | best long-context trade-off | recommended for 128K |
| MTP n-max 1 | higher acceptance but fewer tokens/step | slower overall |
