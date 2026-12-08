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
  `1.1.1-dev`, CUDA 13.0, sm_120. Source commit identified as
  **`aace1f59402c58ada651eb08b736b2edaac597d0`** by SHA-256 matching three files;
  tarball and binary hashes are in `third_party/README.md`.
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

**2026-12-08 continuation (same host, same card):**

* 128K + MTP now loads with `--spec-draft-type-k/v q8_0
  --spec-draft-n-ubatch 64` and main KV Q8-K/Q4-V (or Q4/Q4).
* Sustained decode, 512 tokens: 119 / 101 / 87 / 69 tok/s at 8K / 32K / 64K /
  ~106K prompt. No-MTP: 91 / 76 / 63 / 49.
* Short-context MTP: 121–159 tok/s across Chinese, English, code and JSON.
* MTP acceptance: 71–78% short context, ~50% at ~106K (n-max 2).
* Per-buffer VRAM table: `docs/vram-breakdown.md`. 128K + MTP detail:
  `experiments/128k-mtp/README.md`.
* OpenCode v2.4.5 real-client test (chat, streaming, tool call, multi-turn):
  `docs/opencode-compat.md`.
* Near-128K boundary with the real tokenizer: 120,035 / 126,020 / 130,835 prompt
  tokens all recalled correctly with MTP on; 130,856 + 216 output filled exactly
  131,072 with `finish_reason=length`; 131,420 returned HTTP 400.
* 61-minute mixed-load soak: 1086 requests, 0 server errors, max VRAM 15,793 MiB,
  min free 518 MiB, cgroup peak 9.58 GiB, 5090D 18 MiB, GPU average 95 W.
  The 7 non-OK records were model tool-selection misses.
* Production is staged as Profile A. Files, hashes and rollback:
  `docs/production-deployment.md`.

## 5. 128K + MTP — current state, honestly

* **Fit is solved, speed is not.** 128K + MTP loads with draft KV Q8_0/Q4_0,
  `--spec-draft-n-ubatch 64`, and main KV Q8-K/Q4-V or Q4/Q4. It passes a 120K
  recall test and serves a ~105K-token prompt.
* Default parameters still OOM at the MTP compute buffer (294.63 MiB). A config
  that leaves < ~500 MiB free loads but crashes on the first decode in the CUDA /
  cuBLAS workspace allocation.
* Measured ~106K decode: 67–69 tok/s with MTP (49 without). Short context with
  MTP: 121–159 tok/s. 100 tok/s is met at <=32K, not at 64K/128K.
* MTP acceptance is ~50% on neutral prose. The earlier claim that acceptance is
  the main cause of the depth slowdown is **not proven**: decode also falls with
  MTP off (91 → 49 tok/s), and no kernel-level profiling has separated attention,
  KV, MoE and verifier costs. n-max 2 remains the best setting; 1/3/4 are slower.
* `--spec-draft-cpu-moe` made no measurable difference for in-checkpoint MTP.
* Mixed Q8-K/Q4-V has no compiled FA vector kernel and falls back to F16
  conversion (`ggml/CMakeLists.txt:208`). An experimental build with
  `q8_0-q4_0` added exists outside production; not yet validated for deployment.
* Full component table: `docs/vram-breakdown.md`.

## 6. Tried and failed (with reasons)

* vLLM 0.30: needs ~40 GB of weights on one card.
* SGLang 16 GB paged-experts recipe: unvalidated on real 16 GB hardware and caps a
  request at 16,384 tokens of KV.
* Basalt 0.7 + `.basalt` pack: 4.7 bpw effective, n-gram table quantized (not
  BF16), brand-new engine, unverifiable numerics in the available window.
* EXL3 2.67 bpw: plausible, but Qwen4 hybrid support on this card unverified.
* KV Q4_0 instead of Q8_0: no speed benefit (89.3 vs 88.1 tok/s at 8K).
* `reasoning_effort=off`: the embedded template returns HTTP 500. Fixed in the
  deployment by `config/chat-template-qwen4.jinja` (`--chat-template-file`):
  HTTP 200 with thinking disabled.
* Power limit 90 W / 120 W: below the card's hardware minimum (150 W) and
  root-only anyway.
* `--fit` to auto-shrink: refuses to act when `-ngl` is set by the user.

## 7. Next steps, most valuable first

1. Decide the 128K production profile with the owner. Candidate A keeps Q8-K/Q4-V
   (~67.7 tok/s, no main-KV quality loss on K); candidate B uses Q4/Q4 (~69.3,
   fastest, needs a quality check on the owner workloads); candidate C keeps
   Q8/Q8 with ubatch 128 (~64.2, slowest prefill at ~1536 tok/s).
2. If more speed is required, attack MTP acceptance or the verifier cost, not the
   KV cache. Ideas: benchmark the `q8_0-q4_0` FA rebuild; try a better drafter;
   evaluate IQ2_S (frees 1.1 GB but measured quality is lower) only with the
   owner approval.
3. Vision is still unsupported by this engine build. Do not trade text speed for
   it.
4. Long-run soak (>1 hour) and a second concurrent user on the GPU are still
   untested.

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
| Neutral short-context decode | ≥ 100 tok/s | 121–159 with MTP; 95–96 without |
| 32K-context decode | ≥ 100 tok/s | 101 (MTP) |
| 64K-context decode | ≥ 100 tok/s | 87 (MTP) |
| 128K-context decode | ≥ 100 tok/s | 66.5 median (MTP, Q8-K/Q4-V); 69.3 best single (Q4/Q4); 49 no MTP |
| 128K **and** MTP together | both | loads and serves; speed target missed |
| 120K / 126K / 130K boundary | stable + recall | 3/3 recall at each; 130,856+216 = 131,072 with explicit `length` |
| 1-hour mixed soak | no OOM/crash/leak | 1086 requests, 0 server errors, 61 min |
| Power sweep 90/120/150 W | three points | hardware minimum is 150 W |
| CPU energy | measured | not readable without root |

## 10. Housekeeping

* The model service is **stopped**; the tunnel and nginx are running.
* Profile A production files are staged and backed up; the password-gated
  `model start` is the remaining step. See `docs/production-deployment.md`.
* The old `ctx.probe` (`65536`) is kept as `ctx.probe.bak-20261208`; the new
  launcher treats the plain format as invalid and re-probes at 131072.
* The production key file must stay mode 600 and must never enter this repo.
* GitHub credentials on the deployment host are still expired. The 2026-12-08
  commits were pushed through the owner's Mac using a git bundle; either
  re-authenticate `gh` on the host or repeat that transport for future pushes.
* Experimental engine builds and raw run logs live under the deployment scratch
  directory outside this repo. The two useful ones are the production binary
  (`aace1f59`) and an experimental `q8_0-q4_0` FA build (+~1% at 128K, not
  deployed).

---

## 11. Final production acceptance (2026-12-08, owner-guided)

Full record: `docs/acceptance-2026-12-08.md`, raw data in
`bench/results/acceptance-*.json`.

**Accepted as production: Profile A**, started and stopped by the owner through
the password-gated `model start` / `model stop`. Nothing in the configuration was
changed during acceptance.

Verified against the public endpoint with the production key:

* runtime state: `ctx=131072`, `mtp=on`, `kv=q8_0/q4_0`, draft KV `q8_0/q8_0`,
  draft ubatch 64, patched chat template loaded
* stale `ctx.probe` was fingerprint-invalidated and the context re-probed to
  131072 (15,543 MiB)
* auth: key 200, no key 404, wrong key 404
* streaming: 89 chunks, TTFT 0.51 s, 118 tok/s, `finish_reason=stop`
* `reasoning_effort` `high` **and** `off` both HTTP 200 (template fix confirmed)
* tool calling: two parallel `get_weather` calls
* near-128K: 111,162 and **123,504** prompt tokens both recalled correctly
* 4 concurrent requests serialised as designed (TTFT 0.7/3.5/6.5/9.6 s)
* client cancellation released the slot; next request served normally
* stop: port released, 18 MiB on both GPUs, `runtime.status` removed,
  public API returns **503 JSON**, no-key still 404, static site 200, tunnel active

**One requirement not met, engine-limited:** a 5th concurrent request is **queued,
not rejected**. llama.cpp has no queue-length limit and no 429/503 rejection path
(`tools/server/server-queue.h` holds only two FIFOs; `--parallel` bounds
concurrency, not queue depth). A request is therefore only refused when its
prompt does not fit the context. Practical consequence: while the single slot
runs a 123K-token prompt (~57 s), everything arrives into a queue and waits up to
that long. If a hard rejection is later required, the options are an nginx
`limit_conn` at the public edge or a patch to `server-queue.h` returning 429 —
neither was applied, since both change the reviewed surface.

**Cosmetic, unfixed:** after a successful start the `runtime :` block printed by
`~/.local/bin/model` came out empty in one transcript while `runtime.status` was
correct and its replay prints fine. No functionality depends on it.

**Still open (unchanged):** 100 tok/s at 64K/128K, power sweep (hardware minimum
150 W), CPU energy metering, vision input, re-authentication of `gh` on the host.
