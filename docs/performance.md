> **128K measurement config:** the 121–159 tok/s, 69.3 tok/s at ~106K and ~15.5 GB figures in the 128K sections were measured with **Q8_0 K / Q4_0 V + Q8_0 draft** (Profile A). The current 128K profile uses **Q4_0 K/V + Q4_0 draft** for cross-profile state compatibility and has not been re-benchmarked. The 1M figures use Q4_0/Q4_0 and match the current 1M profile.

> **2026-12-08:** production now runs the Auto Profile supervisor described at the end of this document. The earlier Profile A / 128K-only sections are kept as measurement history.

# Performance — measured results

Everything here was measured on the deployment host. `bench/results/` holds the raw
JSON that produced these tables (`tp-*.json`, `cap-*.json`, `power-*.csv`).

Hardware: RTX 5060 Ti 16 GB (128-bit GDDR7), Ryzen 9 9950X, 123 GiB RAM.
Engine: llama.cpp, `--fa on`, single slot, Q8_0 KV cache.

## Sustained decode, single request

512 generated tokens per run, measured from the SSE stream (time between first and
last token, excluding TTFT). Median of the stated number of runs.

| Build | Speculation | Context | Chinese Q&A | Code gen | JSON | English Q&A |
|---|---|---|---|---|---|---|
| Q2_K_XL | off | 64K | 95.6 | 96.2 | 96.2 | 95.5 |
| Q2_K_XL | off (reasoning low) | 64K | 93.8 | 88.3 | — | — |
| Q2_K_XL | off (reasoning high) | 64K | 94.3 | 93.1 | — | — |
| IQ2_S | off | 131K | 99.7 | 100.4 | 100.2 | — |
| IQ3_XXS | off | 64K | 93.7 | 94.5 | 94.3 | — |
| Q2_K_XL | **MTP** | 64K | **109.7** | **140.5** | **143.1** | — |
| IQ2_S | **MTP** | 64K | **111.5** | **114.1** | **148.3** | — |
| Q2_K_XL | MTP, through the public HTTPS→tunnel path | 64K | 101.9 | 108.6 | 139.5 | — |

## Long context (Q2_K_XL, no speculation, unless stated)

| Depth | TTFT | Decode tok/s |
|---|---|---|
| 32K | 10.5 s | 74.1 |
| 64K | 11.2 s | 61.6 |
| 120K | 19.9 s | 47.1 |
| 131K | 45.2 s | 46.1 |
| 131K, IQ2_S | 46.4 s | 47.0 |
| 32K with MTP (IQ2_S) | 11.5 s | 99.7 |
| 64K with MTP (IQ2_S) | 11.7 s | 84.6 |

## Concurrency (single slot, requests queue)

| Clients | Wall time | Per-client tok/s | Aggregate tok/s |
|---|---|---|---|
| 1 | 2.9 s | 113.5 | 102.3 |
| 2 | 5.7 s | 110.3 / 111.9 | 105.0 |
| 4 | 10.9 s | 107–121 | 108.8 |

The server does not batch: extra requests queue and each one gets full speed when
it runs. That is the intended behaviour for a single-user service.

## Stability

60 sequential requests plus five 4-client bursts, with three mid-stream client
cancellations:

* 60/60 requests returned content, 0 errors
* after cancellation the next request still succeeded
* VRAM flat at 14857 MiB throughout, cgroup memory 9.56 → 9.58 GiB (no leak)

## Power

Measured with `nvidia-smi` polling at 1 s during a 1200-token generation.

| GPU | Average during the window | Peak | Idle |
|---|---|---|---|
| RTX 5060 Ti (in use) | 32.9 W (mixed idle + load) | 111.3 W | 13–20 W |
| Second GPU (reserved, untouched) | 16.5 W | 19.2 W | 15–17 W |

The card's minimum power limit is 150 W (factory default 180 W); it cannot be
lowered on this model, and changing it requires root. CPU package power (RAPL) was
not readable without root, so no CPU energy figure is claimed.

**Energy per token is an estimate, not a measurement of wall power:**
at ~111 W and ~100 tok/s, 1000 tokens ≈ 10 s ≈ 0.31 Wh (GPU board only).
1M tokens ≈ 0.31 kWh. No wall-plug meter was available.

## 2026-12-08 continuation — 128K + MTP measurements

The tables above are the original deployment. The following runs used the same
Q2_K_XL model, the same engine (`llama.cpp aace1f59`, `1.1.1-dev`) and a single
RTX 5060 Ti bound by UUID. All throughput numbers are sustained decode for 512
generated tokens from the SSE stream, excluding TTFT; repeats are medians unless
noted. Prompts are neutral Chinese text, not a JSON shortcut.

### Short context (512 tokens, repeat 3)

Config: `-c 131072 -ctk q4_0 -ctv q4_0 --spec-type draft-mtp
--spec-draft-n-max 2 --spec-draft-type-k q8_0 --spec-draft-type-v q8_0
--spec-draft-n-ubatch 64`, `reasoning_effort=low`.

| Task | Decode tok/s (median) |
|---|---:|
| Chinese Q&A | 121.7 |
| English Q&A | 120.2 |
| Code generation | 145.5 |
| JSON structure | 159.4 |

MTP draft acceptance on these runs was 71–78%. The 100 tok/s target is met for
short context with MTP, and missed without it (original baseline 95–96).

### Context depth sweep (512 tokens)

| Prompt depth | No spec | MTP n-max 2 | Speed-up |
|---|---:|---:|---:|
| 8K | 91.2 | **119.1** | 1.31× |
| 32K | 76.1 | **101.3** | 1.33× |
| 64K | 62.8 | **86.8** | 1.38× |
| ~106K (120K chars) | 49.0 | **69.3** | 1.41× |

MTP acceptance at depth ~106K fell to ~50% (n-max 2). n-max 1 gave higher
acceptance (67%) but fewer tokens per step and only 59.7 tok/s; n-max 4 dropped
to 25% acceptance and 50.1 tok/s. n-max 2 is the best long-context trade-off.

### 128K + MTP candidate configurations at ~106K prompt tokens

| Main KV | Draft KV | Main ubatch | Decode tok/s | Prefill tok/s | Notes |
|---|---|---:|---:|---:|---|
| Q8/Q8 | F16 | 512 | — | — | OOM at MTP compute |
| Q8/Q4 | Q4/Q4 | 512 | 66.5 | 2288 | Q4 draft |
| Q8/Q4 | Q8/Q8 | 512 | **66.5** (median 3) | 2294 | best quality/speed mix |
| Q4/Q4 | Q8/Q8 | 512 | **69.3** | 2301 | fastest; lower main KV precision |
| Q8/Q8 | Q4/Q4 | 128 | 64.2 | 1536 | full Q8 KV, slower prefill |

All of these pass a needle-in-a-haystack recall test at ~94K prompt tokens
(120K characters). None reaches 100 tok/s.

### Prefill

* Main ubatch 512, MTP: ~2294 tok/s at 100K+ prompt.
* Main ubatch 128: ~1536 tok/s.
* No speculation: ~2301–2435 tok/s.
* TTFT for a ~105K-token prompt: ~46 s at ubatch 512, ~69 s at ubatch 128.

The `bench/tpbench.py` prefill column is not usable for repeated runs because
llama-server reuses the prompt cache; the numbers above are taken from the
server's own `prompt eval time` line for the first (cold) request.

### Energy (GPU board only)

A 120K-character task (~105K prompt tokens, 512 generated tokens) with the
Q8/Q4 + Q8 draft config:

* average GPU power over the task: **143.4 W**, peak 151.6 W (1 s/0.5 s polling);
* task energy: **2.19 Wh** (prefill + decode);
* decode-only energy: ~0.29 Wh for 512 tokens → **~0.57 Wh per 1K output tokens**;
* ~**0.47 output tokens per joule** at 66.5 tok/s.

At 120 tok/s short context the GPU does ~0.8–0.9 tokens/J. CPU package power
(RAPL) is root-only on this host, so these are board-level figures, not wall
power. The card's minimum power limit is 150 W, so a 90/120/150 W sweep is not
possible; it is already at 150 W.

### Near-128K boundary (real tokenizer counts, Profile A)

Built with `/apply-template` + `/tokenize`, not character estimates. Prompt and
completion are actual server counts. MTP was on for every 200 response.

| Prompt tokens | max_tokens | Output tokens | Needle | finish_reason | Decode tok/s | MTP (accepted/generated) |
|---:|---:|---:|---|---|---:|---|
| 120,035 | 512 | 35 | ok | stop | 76.3 | 21 / 28 |
| 126,020 | 1024 | 28 | ok | stop | 75.8 | 17 / 22 |
| 130,835 | 236 | 29 | ok | stop | 70.8 | 17 / 24 |
| 130,856 | 1000 | 216 | n/a | length | — | 110 / 207 |
| 131,420 | 16 | — | — | HTTP 400 | — | — |

The 130,856 + 216 case filled exactly 131,072 tokens and stopped with
`finish_reason=length`; no OOM, no crash, no input truncation. The 131,420 case
was rejected with an explicit `exceed_context_size_error` carrying
`n_prompt_tokens` and `n_ctx`. These short-output decode figures are boundary
checks, not the sustained 512-token numbers in the tables above.

### 1-hour mixed-load stability (Profile A)

Run on 2026-12-08 against an isolated Profile A instance (same engine, model,
KV, MTP and patched template as production). Duration **3663 s**
(~61 min), single slot.

| Metric | Result |
|---|---:|
| Requests | 1086 |
| Errors | 7 |
| Max VRAM | 15793 MiB |
| Min free VRAM | 518 MiB |
| Max process RSS | 36.56 GiB |
| Max cgroup memory | 9.58 GiB |
| Max 5090 D v2 VRAM | 18 MiB |
| GPU average power | 95.0 W |
| GPU peak power | 153.52 W |
| GPU energy in window | 96.476 Wh |
| 120K runs / all ok | 3 / True |
| 130K runs | 3 |

The mixed workload covered short Chinese/English Q&A, code and JSON generation,
sequential tool calls, 32K / 64K / 120K / 130K prompts, three-client queuing,
client cancellation and recovery. The 7 non-OK records are model tool-selection
misses (6 first-turn no-call, 1 second-turn null), not server errors. Process RSS
includes file-backed n-gram pages; the cgroup peak (9.58 GiB) is the authoritative
memory number against the 64 GiB limit. Raw summary:
`bench/results/stability-profileA.json`.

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
