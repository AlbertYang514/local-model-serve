# 1M context on a 16 GB GPU — design and measurements

This document describes the 1M long-context profile: how a 35B-parameter MoE
model plus a 1,048,576-token context fits in a 16 GB RTX 5060 Ti, what the real
bottlenecks are, and which configurations were measured.

The short version: it fits, it recalls information at both 25% and 75% depth of a
1,039,856-token prompt, and it is usable for read-long/answer-short workloads.
Prefill is the price: 300 tok/s, about 58 minutes for a full 1M-token prompt.

## Model structure

`Qwen4-35B-A3B` is a hybrid MoE model:

* 40 blocks: 30 Gated-DeltaNet / SSM blocks and **10 full-attention blocks**
  (one every 4th block).
* 16 query heads, 2 KV heads, key/value length 256.
* 256 routed experts, top-8 routing, expert weights 11.53 GB in Q2_K_XL.
* A QSA / lightning indexer with 4 heads, 128-dim indexer keys, `top_k=2048`, and
  k-pooling (`kpool=4`): indexer keys are pooled in blocks of four cells.
* One in-checkpoint MTP layer (`blk.40`).
* A per-layer embedding (PLE) n-gram table: 40.96 GB BF16 or 21.76 GB Q8_0.
  It is read per token, not all at once: about 4 KiB/token at BF16, so a 1M-token
  prompt touches ~4 GB of the table, not 41 GB.

Only the 10 full-attention blocks have a KV cache; the 30 SSM blocks keep a
constant recurrent state. That is why a 1M KV is possible at all.

## Memory accounting at 1M

Measured from the engine allocation log (`llama_kv_cache: size`, `sched_reserve`,
`llama_memory_recurrent`) and `nvidia-smi`.

| Component | q8_0 K / q4_0 V | q4_0 K / q4_0 V |
|---|---:|---:|
| main KV, 10 layers | 8,320 MiB | 5,760 MiB |
| QSA indexer KV, 10 layers | 2,720 MiB (q8) | 1,440 MiB (q4) |
| main compute, ub 512 | 4,115 MiB | 4,115 MiB |
| main compute, ub 256 | 3,196 MiB | 3,196 MiB |
| main compute, ub 128 | 2,737 MiB | 2,737 MiB |
| dense weights on GPU | ~2,200 MiB | ~2,200 MiB |
| MTP draft KV + indexer | 720 MiB | 720 MiB |
| MTP draft compute | 2,149 MiB | 2,149 MiB |
| MTP weights | ~480 MiB | ~480 MiB |
| output matrix (optional CPU) | 417 MiB | 417 MiB |

The q4/q4 1M profile fits because it combines three choices: q4 V and K
(7,200 MiB total KV instead of 11,040), ub 256 (3,196 MiB compute instead of
4,115), and the output matrix on the CPU (417 MiB less VRAM). Without all three,
the MTP draft context does not fit.

## The QSA top-k mask is the compute-buffer bottleneck

Qwen4 implements sparse attention as a **dense f16 mask** over the whole KV:
`sel [n_kv, n_tokens]` per full-attention layer, produced by a fused
`TOP_K_MASK` node. The mask grows with both context and ubatch.

Measured at 1M context (MiB):

| ubatch | main compute | delta vs ub64 |
|---:|---:|---:|
| 512 | 4,114.8 | +1,799.5 |
| 256 | 3,196.4 | +881.1 |
| 128 | 2,736.7 | +421.4 |
| 64 | 2,315.3 | 0 |

Above ub 128 the cost is about **3.59 MiB per ubatch token**; a 1M/ub512 graph
therefore spends 4.1 GiB just on the indexer mask and its temporaries. With a
16 GB card this is the difference between fitting with MTP and not.

A pool-resolution mask would cut this by ~75% (the indexer selects pools of four
cells, not individual cells), but it requires a CUDA FA mask-read change. It is
not implemented here. The production 1M profile uses ub 256 instead.

## The MTP draft context is the second hidden cost

The in-checkpoint MTP context is a separate llama context against the same model.
It allocates:

* its own KV for the single MTP layer at the target context: 576 MiB at 1M with
  q4/q4 (288 K + 288 V), plus 144 MiB for its indexer;
* a **2,149 MiB compute buffer**, independent of the draft ubatch. The draft
  reserves with `n_ctx = target_ctx`; the big fixed tensors are the pooled
  indexer key dequant (128 MiB), the indexer score/mask, and the MoE
  temporaries of the MTP layer.

The MTP draft also processes the prompt tokens into its own KV. That is why
clamping the draft context to 64K works for <=64K prompts but fails at 250K:
the KV allocator runs out at position 65,537. The clamp is kept as an experiment
(`QWEN4_MTP_CTX`), not used by the production 1M profile.

The practical consequence: MTP costs about 2.9 GB at 1M. On 16 GB there is no
room for an expert cache as well. The 1M profile therefore runs with **no expert
cache**, all experts on the CPU (`--cpu-moe`), and the output matrix on the CPU.

## Why BF16 PLE, not Q8_0

The PLE table is the largest file (40.96 GB BF16 / 21.76 GB Q8_0), but it is not
resident all at once. The engine maps it and reads only the rows touched by the
current tokens.

| Metric | BF16 PLE | Q8_0 PLE |
|---|---|---|
| PPL on a fixed mixed corpus (ctx 4096) | 3.0476 ± 0.0475 | 2.9571 ± 0.0453 |
| 64K prefill / decode (256K ctx, no MTP) | 778.7 / 43.3 tok/s | 722.5 / 32.9 tok/s |
| 250K prefill / decode | 753.3 / 24.4 tok/s | 772.7 / 24.3 tok/s |
| resident memory at 250K (VmRSS) | 16.4 GB | 18.3 GB |

BF16 is equal or faster (no dequantization), and the resident memory is nearly
identical because only touched rows are paged in. The PPL difference is small and
does not favor Q8 clearly. BF16 is the default; Q8_0 is a valid smaller-on-disk
alternative if disk space matters.

## Production configuration

`profiles/1m.env`:

```
CTX_FIXED=1048576
UB=256
BATCH=256
KV_TYPE_K=q4_0
KV_TYPE_V=q4_0
SPEC_ENABLED=1
SPEC_N_MAX=2
SPEC_DRAFT_TYPE_K=q4_0
SPEC_DRAFT_TYPE_V=q4_0
SPEC_DRAFT_N_UBATCH=32
SERVER_EXTRA_ARGS="--cpu-moe"
TENSOR_OVERRIDE="per_layer_token_embd=CPU,output=CPU"
```

The serving command becomes:

```
llama-server -m Qwen4-35B-A3B-GSQ-RCO-Q2_K_XL-00001-of-00002.gguf \
  -ngl 99 -fa on -c 1048576 -ub 256 -b 256 \
  -ctk q4_0 -ctv q4_0 --parallel 1 \
  --spec-type draft-mtp --spec-draft-n-max 2 \
  --spec-draft-type-k q4_0 --spec-draft-type-v q4_0 --spec-draft-n-ubatch 32 \
  -ot per_layer_token_embd=CPU,output=CPU --cpu-moe \
  --host 127.0.0.1 --port 8000 --alias qwen4-35b-a3b
```

It starts in ~2 s (weights are mmap'd lazily), allocates ~14.9 GB of VRAM, and
serves the first request after the compute graph is reserved.

## Measured results

All runs on one RTX 5060 Ti 16 GB, Ryzen 9 9950X, 123 GiB RAM, systemd
`MemoryMax=64G`, `MemorySwapMax=0`, second GPU untouched.

### 1M, MTP, two-needle recall

| Metric | Value |
|---|---|
| prompt tokens | 1,039,856 |
| needles at 25% and 75% depth | both recalled |
| prefill | 300.2 tok/s |
| TTFT | 3,464.8 s (57.7 min) |
| decode | 12.8 tok/s |
| MTP acceptance | 77.8% (14/18) |
| VRAM | 15.11 GB (966 MB free) |
| cgroup peak | 3.8 GB |
| VmRSS | 17.8 GB |
| swap | 0 |

The prompt was built with the real tokenizer; the answer contained both codes.
This is a recall test, not a throughput benchmark.

### 512K, MTP with a 3 GiB expert cache

| depth | prefill tok/s | decode tok/s | VRAM | recall |
|---:|---:|---:|---:|---|
| 64K | 683.8 | 47.6 | 14.87 GB | yes |
| 250K | 690.9 | 37.2 | 14.87 GB | yes |
| 500K | 633.4 | 25.8 | 14.88 GB | yes |

This profile uses q8 K / q4 V and `--moe-cache-mib 3072`; it is the best balance
below 512K. It does not fit at 1M with MTP.

### 256K, no MTP

| depth | prefill tok/s | decode tok/s | VRAM |
|---:|---:|---:|---:|
| 64K | 778.7 | 43.3 | 6.0 GB |
| 250K | 753.3 | 24.4 | 6.0 GB |

### Short-context speed in the 1M profile

The 1M profile has all experts on the CPU and no expert cache. Its short-context
decode is lower than the 128K high-performance profile; see the production
measurement in `docs/performance.md` (measured separately, same config as the
production service). Use the 128K profile when short-context speed matters.

## Levers tested

| Lever | Effect | Verdict |
|---|---|---|
| q8 K / q4 V at 1M + MTP | needs ~17.5 GB | does not fit |
| q4 K / q4 V at 1M + MTP | fits at ub 256 with output CPU | **1M profile** |
| ub 512 at 1M | compute 4.1 GiB; does not fit with MTP | rejected for 1M MTP |
| ub 256 | compute 3.2 GiB; 300 tok/s prefill | **1M profile** |
| ub 128 | compute 2.7 GiB; slower prefill | not needed |
| `output=CPU` | −417 MiB, short decode cost | required for 1M |
| `--moe-cache-mib` | 0.7–3 GiB cache | fits only at 512K and below |
| `-ot` PLE=CPU | keeps the n-gram table out of VRAM | required |
| indexer KV q4 when K=q8 | −1.28 GiB at 1M | optional patch, not needed for q4/q4 |
| MTP ctx clamp | −2.4 GiB, breaks > clamp | experimental only |
| `--no-kv-offload` | moves KV to host RAM | rejected: attention becomes host-bandwidth bound |

## Reproduce

The repository ships `bench/longctx/` with the tokenizer-exact probe and a
two-needle variant. The measured raw lines are in
`bench/results/1m/measurements.jsonl`. The full experimental log is not part of
the repository; this document and the raw measurement lines are the reproducible
subset.

The recommended workflow is:

1. build the engine with the mixed FA kernels (see `scripts/build_llama.sh`);
2. fetch the Q2_K_XL split and the BF16 n-gram table;
3. select the `1m` profile and start the service;
4. use `bench/longctx/probe_two_needle.py` for a recall check;
5. use `bench/longctx/summarize.py` to render the measurements.

## Limits

* 1M prefill is 57.7 minutes. This profile is for long-document question
  answering, not interactive long-form generation.
* K/V are q4_0 at 1M. This is required to fit MTP; the two-needle test passes,
  but no 1M PPL was measured (it would take hours).
* The output matrix runs on the CPU; short-context decode is slower than the
  128K profile.
* No expert cache at 1M. Decode at depth is 12.8 tok/s.
* The QSA mask could be reduced by a pool-resolution FA kernel; that is future
  work, not a production claim.

## Auto Profile (2026-12-08, current production)

Production runs the auto supervisor on `127.0.0.1:8000`; the default child is
128K, with a 1M child on demand. The client sees `n_ctx=1048576`. The threshold is
`input_tokens + max_tokens × n`; above 131072 the supervisor switches to 1M, and a
short request after a 5 s dwell switches back. Requests are serialised; only one
child is resident.

State handover uses tmpfs (`handover.bin`, 4 GiB cap, 30 min TTL) through the
upstream slot save/restore endpoints. The slot file includes main KV, QSA indexer,
Gated DeltaNet recurrent state, MTP draft KV, speculative state, and the upstream
context checkpoints (PR #26004). Restored prefixes recompute only the new tokens;
an oversized or non-matching state falls back to a full prefill. A Gated DeltaNet
state is never truncated.

Same 4K prompt, temperature 0, one RTX 5060 Ti:

| Scenario | cache_n | prompt_n | switch | snapshot |
|---|---:|---:|---:|---:|
| Same profile continuation | 5,664 | 20 | — | — |
| 128K → 1M | 5,678 | 19 | 1.87 s | 331 MB |
| 1M → 128K | 5,664 | 19 | 2.54 s | 331 MB |

1M short-context decode (512 tokens): Chinese 36.5, English 40.0, code 49.4,
JSON 44.9 tok/s. The 128K profile remains the short-context choice at 121–159 tok/s.
A cancelled generation can leave a tail the client never received; the engine then
uses the checkpoint fallback or a full prefill. This is a known performance limit,
not a correctness issue.
