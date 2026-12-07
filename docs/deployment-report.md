# Deployment report — Qwen4-35B-A3B on a single 16 GB Blackwell card

> Historical document of the initial 2026-12-07/08 deployment. Later fixes and
> Profile A deployment are in `docs/continuation-report.md` and
> `docs/production-deployment.md`. Numbers below are kept as measured then.

This is the report of the deployment that this repository was extracted from.
It is kept verbatim in substance (paths and hostnames generalised) because it
documents both what worked and what did not.

Date: 2026-12-07 → 2026-12-08. Model service stopped at the end; tunnel and nginx
left running.

## Final result table

| Item | Requirement | Measured | Pass |
|---|---|---|---|
| Main model | Qwen4-35B-A3B | Qwen4-35B-A3B, GSQ-RCO Q2_K_XL + BF16 n-gram | yes |
| GPU | one card only | pinned by UUID; second card stayed at 18 MiB | yes |
| RAM | ≤ 64 GiB | cgroup `MemoryMax=64G`, no swap, peak ≈ 9.6 GiB | yes |
| Context | 131072 | single slot 131072; recall verified at 131K | yes (without MTP) |
| Single-request decode | ≥ 100 tok/s | 95–96 neutral, 110–148 with MTP | **no** |
| 128K long-context decode | separate check | ≈ 46 tok/s | **no** |
| Public API | works | HTTPS + Bearer, streaming, 503 when stopped | yes |
| Tool calling | works | 9/9 with reasoning on, 0/9 with it off | yes (with reasoning) |
| Start/stop | works | idempotent, port released, 18 MiB after stop | yes |
| Resource release | works | soak: 60 requests, 0 errors, no VRAM growth | yes |
| GPU isolation | complete | see above | yes |
| Power tuning | 90/120/150/default | card minimum is 150 W, already at 150 W | not possible |

## Model verification

`Qwen/Qwen4-35B-A3B` is real: Apache-2.0, not gated, `Qwen4MoeForConditionalGeneration`
(`qwen4exp`). 40 layers = 10 × (3 Gated DeltaNet → MoE, 1 Qwen Sparse Attention → MoE),
256 routed experts top-8 + 1 shared, 35B total / 3B active, 20B n-gram table, 2B MTP,
1,048,576 native context, vision encoder present.

## Engine

llama.cpp upstream master tarball, built as `1.1.1-dev` with
`-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=120 -DGGML_NATIVE=ON`, CUDA 13.0,
GCC 13.3, driver 595.112.07. Tarball build → no commit id in the binary.

## Resource allocation

* weights 12.96 GB (Q2_K_XL) on GPU
* KV (131072, Q8_0) + compute buffers ≈ 14.9 GB peak VRAM at 128K, ~1.2 GB headroom
* process RSS ≈ 1.7 GiB; cgroup memory ≈ 9.6 GiB under long-context load
* `-t 12 -tb 12` (12 of 16 physical cores, leaving headroom for other workloads and the desktop)

## Context behaviour

| Build | 8K | 32K | 64K | 96K | 131K |
|---|---|---|---|---|---|
| IQ3_XXS | ok | ok | ok | OOM | OOM |
| Q2_K_XL | ok | ok | ok | ok | ok |
| IQ2_S | ok | ok | ok | ok | ok |

Over-sized prompts get `HTTP 400 request exceeds the available context size` — an
explicit error, never silent truncation.

## Quality checks

Self-built six-item set (Chinese arithmetic, English reasoning, code repair, strict
JSON, two-tool parallel call, needle-in-a-haystack). Raw results in
`bench/results/cap-*.json`.

| Config | zh math | en reasoning | code | JSON | tools | long recall |
|---|---|---|---|---|---|---|
| Q2_K_XL, reasoning off (broken path) | wrong (2.4h) | ok | ok | ok | 1/2 | ok |
| Q2_K_XL, reasoning low | ok (4.5h) | ok | ok | ok | 1/2 (later 9/9) | ok at 131K |
| IQ2_S, reasoning low | ok | ok | ok | ok | 2/2 | ok at 131K |
| IQ3_XXS, reasoning low | ok | ok | ok | ok | 1/2 | ok at 64K |

Two observations that matter more than the pass counts:

1. With reasoning effectively disabled the model gets the arithmetic problem wrong
   (2.4 h instead of 4.5 h), which is exactly why artificially disabling reasoning
   for speed is not acceptable.
2. Tool calls are unreliable without reasoning, reliable with it.

## Why 100 tok/s was not reached

Not a configuration error. In order of impact:

1. **Memory bandwidth.** The card has ~448 GB/s. Each token reads the 9 active
   experts of all 40 layers plus the dense path — roughly 0.4 GB per layer — so the
   ceiling for this model/card pair sits at ~90–110 tok/s. Measured 95–96 without
   speculation and 110–148 with it, which matches that estimate.
2. **KV + compute buffers scale with context.** At 131K the cache and buffers fill
   the card (14.9 GB), leaving no room for the MTP draft buffers, which is why
   128K and MTP could not be run together with default parameters.
3. **Attention cost grows with depth**: 98 tok/s at depth 0 → 46 tok/s at 131K.
4. **16 GB is a hard wall**: the highest-quality 3.25 bpw build (IQ3_XXS, 100.2% of
   BF16 upstream) OOMs above 96K, so the deployment had to stay at 3.00 bpw.

## What was verified about the isolation

* every benchmark run started with `CUDA_VISIBLE_DEVICES=GPU-<in-use-uuid>`
* the unit allows only that card's device nodes (`DevicePolicy=closed`)
* 60 power samples over 99 minutes: the reserved card stayed at 18 MiB and 15–19 W
* its power limit was never modified

## Known gaps

Vision input, CPU power metering, `reasoning_effort=off`, 128K+MTP, power-limit
sweep, real OpenCode client, engine commit pinning. See `known-issues.md`.
