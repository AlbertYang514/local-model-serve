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
