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
