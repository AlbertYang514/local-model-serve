# Deployment architecture

```
client (OpenAI SDK / OpenCode / curl)
   │  HTTPS + Bearer token
   ▼
public host: nginx
   │  /v1/  → 127.0.0.1:18000      (auth map, 10 r/s, SSE unbuffered)
   ▼
public host: reverse SSH tunnel (systemd, Restart=always)
   │  -R 127.0.0.1:18000 → 127.0.0.1:8000
   ▼
inference host
   │  127.0.0.1:8000  (never public)
   ▼
llama-server (systemd --user unit, MemoryMax=64G, one GPU by UUID)
   │
   └─ GGUF weights on local disk, n-gram table read from page cache
```

## Layers and where they live

| Layer | Template in this repo | Notes |
|---|---|---|
| inference process | `scripts/serve.sh`, `config/systemd/local-model-serve.service` | user-level systemd, not enabled at boot |
| lifecycle commands | `scripts/model`, `scripts/model-start`, `scripts/model-stop`, `config/sudoers.model-commands` | `model start` / `model stop`, password every time |
| public entry | `config/nginx/model-api.conf`, `config/nginx/model-api-auth.conf`, `config/nginx/nginx.conf.fragment` | rendered by `scripts/nginx-render.sh` |
| tunnel | `config/templates/model-api-tunnel.service.template` | one SSH identity, loopback-only binding |

## Design decisions worth knowing

**GPU pinning by UUID.** The host has a second GPU that belongs to other
workloads. Everything pins by `GPU-…` UUID and the unit restricts device nodes to
`/dev/nvidia0`; the service never sees the other card.

**No auto-start, no auto-restart.** A model reload costs ~25 s and several GB of
I/O. Restarting automatically would also silently undo a deliberate `model stop`.
`Restart=no` and no `WantedBy=`.

**Password on every start/stop.** `sudo` caches credentials for ~15 minutes, which
would make a `NOPASSWD` wrapper effectively passwordless. The wrapper calls
`sudo -k` before and after the check, and the real scripts are root-owned copies
under `/usr/local/sbin`, so the unprivileged user cannot edit what sudo will run.

**503 instead of 502 when stopped.** When the backend is down, the tunnel still
accepts connections and drops them, so nginx would answer with its generic 502
page. The upstream has a dead backup member so this becomes a 503 that is served
by a JSON handler inside the vhost.

**Context auto-probe with invalidation.** MTP and long context compete for the
same VRAM. Instead of hard-coding a context size that may fail on a slightly
different host, the launcher tries a ladder of context sizes at first start,
keeps the first one that actually loads, and caches it in `ctx.probe`. The cache
line stores a SHA-256 fingerprint over the GPU UUID, model file identity, engine
binary identity/version, KV types and speculation parameters, plus the VRAM the
loaded model used. A changed fingerprint forces a re-probe, and a cached value is
ignored when current free VRAM is below `used + GPU_CACHE_HEADROOM_MIB`.

## Processes touched on the host

* `local-model-serve.service` (user) — the only thing `model start` enables
* reverse tunnel unit (system) — started at boot, untouched by the model commands
* nginx (system) — config reload only, never restarted by the model commands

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
