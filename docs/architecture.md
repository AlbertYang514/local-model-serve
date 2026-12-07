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
