# Final production acceptance — 2026-12-08

Owner-performed start/stop; all checks below were run against the **public HTTPS
endpoint** with the production key, on the production Profile A configuration.
No business code, configuration or key was modified during acceptance.

Host: RTX 5060 Ti (pinned by UUID) + a second GPU that stayed at 18 MiB throughout.

## 1. Start and runtime state

`model start` was run by the owner (password prompt as designed).

| Check | Expected (Profile A) | Observed |
|---|---|---|
| Unit | `qwen4-api` active | active, MainPID present |
| Context | 131072 | `ctx=131072` |
| Speculation | MTP on | `mtp=on`, `--spec-draft-n-max 2`, draft KV `q8_0/q8_0`, draft ubatch 64 |
| Main KV | K `q8_0`, V `q4_0` | `kv=q8_0/q4_0` |
| Chat template | patched template file | `--chat-template-file …/chat-template-qwen4.jinja` |
| VRAM | ~15.5 GB | 15,543 MiB at start, 15,791 MiB during MTP traffic |
| Second GPU | untouched | 18 MiB, 14.4 W, limit unchanged (480 W) |
| RAM cap | 64 GiB, no swap | `MemoryMax=68719476736`, `memory.swap.max=0`, peak 7.4 GiB |
| Port | loopback only | `127.0.0.1:8000` |

The stale `ctx.probe` (`65536`, pre-fingerprint format) was correctly invalidated:

```
model-serve: probe cache fingerprint changed; re-probing
model-serve: spec=mtp ctx=131072 (probed, vram=15543MiB)
```

**Cosmetic defect (not fixed, no functional impact):** the `runtime :` block that
`~/.local/bin/model` appends after a successful start printed empty once. The file
`runtime.status` was written correctly (verified by reading it directly, and a
replay of the same shell logic prints it), so the block content is fine; the
transcript lost it. Worth a look next time the wrapper is touched; nothing
depends on it.

## 2. Public API

| Check | Result |
|---|---|
| `GET /v1/models` with key | 200, `["qwen4-35b-a3b"]` |
| No key | 404 (endpoint not advertised) |
| Wrong key | 404 |
| SSE streaming | 89 chunks, TTFT 0.51 s, 118 tok/s, `finish_reason=stop` |
| `reasoning_effort=high` | 200, 13 chunks, 151 tok/s |
| `reasoning_effort=off` | **200** (previously HTTP 500) — template fix confirmed |
| Tool calling | 2 × `get_weather`, parallel, correct arguments |
| Near-128K context | 111,162 prompt tokens → recalled, 50.6 s |
| Near-128K context, higher | **123,504 prompt tokens → recalled**, 57.5 s |

Raw: `bench/results/acceptance-auth-stream.json`, `acceptance-longctx.json`,
`acceptance-longctx-140k.json`.

OpenCode: no client is installed on either host, so it could not be re-run here.
The recorded v2.4.5 client test is in `docs/opencode-compat.md`; the API surface
OpenCode uses (models, SSE, tool calls, multi-turn) passed again above.

## 3. Concurrency and queueing

| Check | Result |
|---|---|
| 4 concurrent requests | all accepted; strictly serialised — TTFT 0.68 / 3.5 / 6.5 / 9.6 s, 134–144 tok/s each |
| 5th request | **queued, then served** at +10.3 s — **not rejected** |
| Client cancellation | stream dropped after 26 chunks; next request served normally |
| Follow-up after cancel | 39 chunks, normal |

**Deviation from the acceptance requirement, with cause.** The requirement was
"the 5th request is rejected". This engine has no such behaviour and no knob for
it: `tools/server/server-queue.h` implements only two FIFO queues
(`queue_tasks`, `queue_tasks_deferred`); `--parallel 1` limits how many run at
once, and there is no queue-length limit or 429/503 rejection path anywhere in
`tools/server/`. The observable behaviour is therefore *bounded by the KV cache,
not by a queue limit*: a request queues while the single slot is busy, and is
only refused if its prompt does not fit in the context.

Consequence for sizing: with one slot, a 123K-token request occupies the GPU for
~57 s and every request arriving in that window waits that long. That is the real
limit of this deployment, not a queue cap.

Options if rejection is required (none applied — they change the public path or
the engine):

1. nginx `limit_conn` / a small queue-aware proxy in front of `/v1/` — adds a
   configuration layer to the public edge.
2. Patch `server-queue.h`/`server-context.cpp` to return 429 above N queued
   tasks — engine source change, needs a rebuild and revalidation.

## 4. Stop and release

`model stop` was run by the owner.

| Check | Result |
|---|---|
| Unit | inactive, MainPID 0 |
| Port 8000 | released |
| GPU | 18 MiB, 5.7 W, power limit 150 W (unchanged) |
| `runtime.status` | removed by the stop path |
| Public API with key | **503** with JSON body `model not running - start it with model start` |
| Public `/v1/chat/completions` with key | 503 |
| Public API without key | 404 |
| Static site on the same nginx | 200 |
| Reverse tunnel | active, `127.0.0.1:18000` bound on the public host, unchanged |
| Second GPU | 18 MiB, untouched |

## 5. Summary

Profile A is accepted as the production configuration. Runtime state, public
authentication, streaming, the reasoning-effort fix, tool calling and near-128K
context all behaved as documented. The one unmet item is the *rejection* of a 5th
concurrent request, which the engine cannot do; it queues instead. Everything was
returned to the stopped state afterwards with the tunnel and nginx untouched.
