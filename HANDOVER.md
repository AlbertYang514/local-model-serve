# HANDOVER

Everything the next person (or agent) needs to continue this work. Written at the
moment the repository was extracted from a live deployment, so it is candid about
what is done and what is not.

## 1. Where production lives

| Thing | Production path | Repo counterpart |
|---|---|---|
| Serve scripts dir | `/opt/model-serve` (originally `/home/<user>/apps/qwen-api`) | `scripts/serve.sh` |
| Engine build | `/opt/model-serve/llama.cpp` | `scripts/build_llama.sh` (source not vendored) |
| Weights | `/data/models/qwen4-gsq/` | `scripts/fetch-model.sh` |
| Env file | `/etc/model-serve/model-serve.env` | `config/model-serve.env` |
| User unit | `~/.config/systemd/user/local-model-serve.service` (production name: `qwen4-api`) | `config/systemd/…` |
| Lifecycle | `~/.local/bin/model` → `/usr/local/sbin/model-start|model-stop` | `scripts/model`, `scripts/model-start`, `scripts/model-stop`, `config/sudoers.model-commands` |
| API key | `/opt/model-serve/api.key`, mode 600 | never committed |
| Public vhost | public host `/etc/nginx/sites-available/…` | `config/nginx/model-api.conf` (templated) |
| Auth map | public host `/etc/nginx/conf.d/…-auth.conf` | `config/nginx/model-api-auth.conf` |
| Tunnel | system unit with `-R 127.0.0.1:18000:127.0.0.1:8000` | `config/templates/model-api-tunnel.service.template` |

Production uses a private domain, a private host name, a specific GPU UUID and a
fixed user path (`/home/<user>`). None of those appear in this repo (only a note like `/home/<user>`); the scripts
read them from the env file. The production scripts are functionally identical to
the ones here except for those literals.

**Do not assume the repo runs production.** Production keeps its own copies; a
change here must be applied deliberately, and only after `model stop`.

## 2. What is actually running

* Engine: llama.cpp built from the upstream master tarball on 2026-12-07,
  `1.1.1-dev`, CUDA 13.0, sm_120. **No commit id** — a reproducibility gap.
* Model: `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF`, `Q2_K_XL` split 1 of 2
  (sha256 prefix `a9664f034322c58aa2f2`), plus the shared BF16 n-gram table
  (`6088a9e6564395bd4e24`) symlinked as split 2 of 2.
* Speculative decoding: in-checkpoint MTP, `--spec-draft-n-max 3`.
* KV: Q8_0 for both K and V. Draft KV is left at its default **F16**.
* `--reasoning-effort low`, `-t 12 -tb 12`, single slot, `--fa on`.

## 3. Optimisations that are verified and in place

1. GPU pinned by UUID + `DevicePolicy=closed` → the second card is never touched
   (measured 18 MiB / 15–19 W throughout).
2. cgroup `MemoryMax=64G`, `MemorySwapMax=0`; peak observed 9.6 GiB.
3. Context auto-probe: tries 64K → 57K → 49K → 32K and caches the winner.
4. MTP on by default: +15 to +55 tok/s depending on how predictable the output is.
5. Single slot (`--parallel 1`) so a request never silently loses context.
6. nginx: unbuffered SSE, 1 h read timeout, rate limit, JSON 503 when stopped.
7. Password on every `model start|stop`, without widening sudo.

## 4. Measured results (see `docs/performance.md` for the tables)

* 95–96 tok/s short context without speculation; 110–148 with MTP.
* 74 / 62 / 46 tok/s at 32K / 64K / 131K (no speculation).
* 131K context fits without MTP (14.9 GB); 96K+ OOMs on IQ3_XXS.
* 1/2/4 concurrent clients → 102/105/109 tok/s aggregate (queued).
* 60-request soak: zero failures, no VRAM or memory growth, cancellation-safe.

## 5. 128K + MTP — current state, honestly

* With **default** parameters it does not fit: the MTP draft context fails to
  allocate ~295 MiB of compute buffers at `-c 131072`.
* This is **not proven to be fundamental**. Three levers remain untested:
  `--spec-draft-type-k/v q8_0` (the draft cache is F16 today; halving it is the
  biggest single win), `--spec-draft-n-ubatch 64/128/256` (shrinks draft compute
  buffers), and `--spec-draft-cpu-moe` (draft experts to RAM — RAM is not the
  constraint, peak usage was 9.6 of 64 GiB).
* `experiments/128k-mtp/` holds the plan, the source findings (exact file:line
  references) and `probe-ladder.sh` to re-run the ladder.
* Missing measurement: the per-buffer VRAM breakdown. The engine logs it
  (`src/llama-model.cpp:2154`, `src/llama-context.cpp:907`,
  `src/llama-memory-recurrent.cpp:155`); it was not captured before the run was
  stopped. Capture it first — the task that led here explicitly asked "which
  component causes the OOM", and that question is still unanswered.

## 6. Tried and failed (with reasons)

* vLLM 0.30: needs ~40 GB of weights on one card.
* SGLang 16 GB paged-experts recipe: unvalidated on real 16 GB hardware and caps a
  request at 16,384 tokens of KV.
* Basalt 0.7 + `.basalt` pack: 4.7 bpw effective, n-gram table quantized (not
  BF16), brand-new engine, unverifiable numerics in the available window.
* EXL3 2.67 bpw: plausible, but Qwen4 hybrid support on this card unverified.
* KV Q4_0 instead of Q8_0: no speed benefit (89.3 vs 88.1 tok/s at 8K).
* `reasoning_effort=off`: template conflict, HTTP 500 (engine bug).
* Power limit 90 W / 120 W: below the card's hardware minimum (150 W) and
  root-only anyway.
* `--fit` to auto-shrink: refuses to act when `-ngl` is set by the user.

## 7. Next steps, most valuable first

1. Capture the buffer breakdown at 128K+MTP (see §5). ~10 minutes of work.
2. Draft KV → Q8_0, then draft ubatch 128/64. Re-run the ladder. If it loads at
   131072, re-run the depth sweep and record the exact numbers.
3. If still short, try `--spec-draft-cpu-moe` and measure the speed cost; a
   PCIe-bound draft may still win if the draft only runs 3 tokens ahead.
4. Only then consider: pinning the engine commit, enabling vision (needs engine
   support for the Qwen4 vision tower), and a real OpenCode client test.

## 8. How to test, deploy, roll back

**Test** (any host, service running):

```bash
cd bench
MODEL_SERVE_KEYFILE=/opt/model-serve/api.key python3 tpbench.py --tag local --effort low --max-tokens 512 --repeat 3
MODEL_SERVE_KEYFILE=/opt/model-serve/api.key python3 capbench.py --tag local --effort low
python3 soak.py            # needs the unit name for cgroup sampling
python3 conc.py
```

**Deploy a change to production:**

```bash
model stop
# edit /opt/model-serve/serve.sh or the env file
model start          # watch: "model-serve: spec=... ctx=..."
curl -s localhost:8000/v1/models -H "Authorization: Bearer $(cat /opt/model-serve/api.key)"
```

**Roll back:**

```bash
model stop
cp /opt/model-serve/serve.sh.bak /opt/model-serve/serve.sh
rm -f /opt/model-serve/ctx.probe        # force a re-probe of the context ladder
model start
```

The nginx side has its own backup directory from before the change; restore it and
`nginx -t && systemctl reload nginx`.

## 9. Acceptance items still failing

| Item | Target | Now |
|---|---|---|
| Neutral short-context decode | ≥ 100 tok/s | 95–96 (110+ only with MTP) |
| 128K-context decode | ≥ 100 tok/s | ~46 |
| 128K **and** MTP together | both | not yet achieved |
| Power sweep 90/120/150 W | three points | hardware minimum is 150 W |
| CPU energy | measured | not readable without root |

## 10. Housekeeping

* The model service is **stopped**; the tunnel and nginx are running.
* `ctx.probe` currently holds `65536`. Delete it after changing speculation or KV
  settings.
* The production key file must stay mode 600 and must never enter this repo.
* GitHub credentials on the deployment host were expired when this was written;
  the first commit is local-only until someone re-authenticates with `gh auth login`.
