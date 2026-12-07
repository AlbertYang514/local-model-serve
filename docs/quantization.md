# Quantization comparison

All numbers below were measured on the deployment host unless marked otherwise.

## Candidates

The upstream model is `Qwen/Qwen4-35B-A3B` (Apache-2.0): 40 layers, 256 routed
experts per layer with top-8 routing plus one shared expert, 20B-parameter n-gram
(PLE) table, 1 native MTP layer, 1M native context.

The builds used here come from `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF`, which
applies GSQ (learned scalar quantization) and RCO (per-tensor bit allocation under a
total size budget) and then writes standard GGUF. The n-gram table ships separately
at **BF16**, which is what this deployment uses; it lives in system RAM.

| Build | bpw | Weights on GPU | Notes |
|---|---|---|---|
| IQ2_S | 2.75 | 11.88 GB | smallest |
| Q2_K_XL | 3.00 | 12.96 GB | **deployed default** |
| IQ3_XXS | 3.25 | 14.03 GB | upstream reports 100.2% of the BF16 task average |
| IQ3_S | 3.50 | 15.11 GB | not downloaded here |

Upstream card figures (reproduced, not measured here): task average relative to
BF16 is 95.3% (IQ2_S), 96.0% (Q2_K_XL), 100.2% (IQ3_XXS), 98.4% (IQ3_S).

## Measured on the deployment host

Hardware: RTX 5060 Ti 16 GB, Q8_0 KV cache, single slot, `--fa on`, no speculation
unless stated. Generation speed = median of repeated 512-token generations
measured client-side from the SSE stream.

| Build | Max ctx with Q2_K_XL-class weights and MTP | Context that fits *without* MTP | Short-context decode |
|---|---|---|---|
| IQ3_XXS | — | 64K ok, 96K/128K OOM | 93.7–94.5 tok/s |
| Q2_K_XL | 64K | 131072 | 95.5–96.2 tok/s |
| IQ2_S | 64K | 131072 | 99.7–100.4 tok/s |

Context depth sweep (Q2_K_XL, no speculation):

| Depth | Prefill tok/s | Decode tok/s |
|---|---|---|
| 0 | 2948 | 98.3 |
| 8K | 2793 | 89.3 |
| 32K | 2600 | 74.1 |
| 64K | 2380 | 61.6 |
| 120K | — | 47.1 |
| 131K | — | 46.1 |

## Why Q2_K_XL is the default

* IQ3_XXS has the best published quality but cannot hold 96K+ context, and the
  deployment target is long context.
* IQ2_S is ~4% faster but has a lower published quality score and, on this host,
  failed a two-tool parallel call when reasoning was disabled.
* Q2_K_XL is the only build that reached 131072 without speculation *and* still
  leaves room for MTP at 64K.

## KV cache formats

Available KV cache types in this llama.cpp build (`common/arg.cpp: kv_cache_types`):
`f32, f16, bf16, f8_e4m3, q8_0, q4_0, q4_1, iq4_nl, q5_0, q5_1`.

Measured at 8K depth, Q8_0 vs Q4_0: 89.30 vs 88.12 tok/s — no benefit, so Q8_0 is
kept for quality. NVFP4 KV caches are *not* a supported KV type in this engine;
the "native NVFP4 KV" in the upstream model card refers to the vLLM/SGLang path,
not to llama.cpp.
