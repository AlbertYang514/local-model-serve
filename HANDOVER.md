# HANDOVER

Current as of 2026-12-08. One service, one 16 GB GPU, two profiles, automatic
context scheduling, and RAM state handover.

## 1. Production layout

| Thing | Production path | Repo counterpart |
|---|---|---|
| Common env | `<serve-home>/model-serve.env` (600) | `config/model-serve.env` |
| Active profile | `<serve-home>/profile` (`auto` by default) | written by `model use` |
| Profiles | `<serve-home>/profiles/{1m,128k}.env` | `scripts/profiles/` |
| Manual launcher | `<serve-home>/serve.sh` | `scripts/serve.sh` |
| Auto supervisor | `<serve-home>/auto/serve.py` | `scripts/auto/serve.py` |
| Child launcher | `<serve-home>/auto/child.sh` | `scripts/auto/child.sh` |
| ExecStart | `<serve-home>/auto-exec.sh` | `scripts/auto/run.sh` |
| Lifecycle wrapper | `~/.local/bin/model` | `scripts/model` |
| Root gate | `/usr/local/sbin/model-{start,stop}` (unchanged) | `scripts/model-{start,stop}` |
| slot snapshots | `<serve-home>/tmpfs/handover.bin` | runtime only |
| User unit | `~/.config/systemd/user/qwen4-api.service` | `config/systemd/` |
| API key | `<serve-home>/api.key` (600) | never committed |
| Public entry | nginx + reverse SSH tunnel (unchanged) | `config/nginx/`, `config/templates/` |

The service listens on `127.0.0.1:8000`. The supervisor owns the only child:
128K on `127.0.0.1:8101` (default) or 1M on `127.0.0.1:8102`. Never bind a child
to 8000. The second GPU is outside the unit's device allow-list.

## 2. Auto Profile behavior

* `/v1/models` always reports `n_ctx=1048576`; the model ID and API key are
  unchanged.
* The supervisor counts the real rendered prompt (`/v1/chat/completions/input_tokens`,
  which includes chat template, system prompt, history and tools) plus the
  generation reserve (`max_tokens × n`, default 1024 when absent).
* Total ≤ 131072 → 128K profile. Total > 131072 → 1M profile.
* Total > 1,048,576 → HTTP 400 `context_length_exceeded`.
* Default child is 128K. A short request on 1M switches back after a **5 s**
  dwell (`AUTO_MIN_1M_DWELL`), so alternating requests do not flap.
* Requests are serialised. A switch waits for the active request, saves state,
  unloads the old child, starts the new one, restores state, then serves queued
  requests. One child is resident at a time.
* Profile-specific settings are Q4_0 K/V **and Q4_0 MTP draft KV for both
  profiles**, so a slot saved by one profile can be loaded by the other.
* `model use auto|1m|128k` writes `<serve-home>/profile`; `model start [profile]`
  switches and starts through the existing password gate. `model stop` is stopped
  by the unchanged root script.

## 3. Engine changes

Engine: `/data/qwen4-deploy/llama3` (experimental build; production `llama2` is
untouched as a rollback engine). Upstream **PR #26004 / 033df86b** is present:
`save_slot_checkpoints` / `load_slot_checkpoints`, `SCKP` appendix, draft-state
test load, and bool-returning checkpoint `load_tgt/load_dft`.

Local changes on top of upstream:

1. `llama_state_seq_load_data` (load a slot state from memory), `llama_reset_timings`,
   `llama_get_ctx_size`.
2. `[TAG_AUTO_PREFIX]` in `update_slots`: a restored prompt that is a prefix of
   the new request keeps the restored KV/recurrent/MTP state and evaluates only
   the new tail. The restored state is not rewound.
3. `[TAG_AUTO_NO_TRUNCATE]`: a slot state larger than the target context is
   **rejected**; a Gated DeltaNet recurrent state cannot be truncated. The slot is
   emptied and the request is prefilled from scratch.
4. `[TAG_AUTO_CKPT_REUSE]`: checkpoints are kept when their `pos_max` is inside
   the divergence, even if their saved `n_tokens` is larger (cancelled turn).
   `get_reuse()` can then restore target + draft + spec and prefill the rest.
5. UI download disabled during offline builds (`LLAMA_UI_OFFLINE`).
6. Supervisor: `/slots/0?action=save|restore` to/from tmpfs, 4 GiB cap, 30 min TTL,
   delete on stop; `n_saved` / `n_restored` parsing; child death returns 502,
   never retries a request.

Patches and build notes are in `patches/` and `third_party/README.md`.

## 4. Validated numbers

Same 4K prompt, `temperature=0`, one RTX 5060 Ti, 64 GiB cgroup, no swap.

| Scenario | cache_n | prompt_n | switch | snapshot |
|---|---:|---:|---:|---:|
| Same profile continuation | 5,664 | 20 | — | — |
| 128K → 1M | 5,678 | 19 | 1.87 s | 331 MB |
| 1M → 128K | 5,664 | 19 | 2.54 s | 331 MB |

* 1M profile: 1,039,856-token prompt, two-needle recall 2/2, prefill 300.2 tok/s,
  decode 12.8 tok/s, MTP 77.8%, VRAM 15.11 GB.
* 128K profile: 121–159 tok/s short context; public API and streaming verified.
* Snapshot includes 2–3 context checkpoints (136–205 MiB appendix); save
  0.06–0.08 s, restore 0.15–0.19 s.
* `/v1/models` returns `n_ctx=1048576`; short requests run on 128K and the
  response is streamed normally.

## 5. Known limitation

A **cancelled** generation leaves tokens in the child that the client never
received. A follow-up turn with the client's shorter prefix may not match the
saved tail; the engine then uses the upstream checkpoint fallback, and if no
valid checkpoint is inside the shared prefix it full-prefills. This is a
performance limitation, not a correctness bug: no recursive state is truncated
and no request is silently reused. The checkpoint-keep patch narrows this case;
it does not change the client API or add a token-acknowledgement protocol.

## 6. Backup and rollback

Before the auto/1M update: `<serve-home>/backup-20261208-1m/` contains
`model-serve.env`, `serve.sh`, `model`, `qwen4-api.service`, `ctx.probe`,
`SHA256SUMS`.

```bash
model stop
cp <serve-home>/backup-20261208-1m/serve.sh <serve-home>/serve.sh
cp <serve-home>/backup-20261208-1m/model-serve.env <serve-home>/model-serve.env
cp <serve-home>/backup-20261208-1m/model ~/.local/bin/model
cp <serve-home>/backup-20261208-1m/qwen4-api.service ~/.config/systemd/user/qwen4-api.service
systemctl --user daemon-reload
model start
```

The old 128K launcher and unit are a complete rollback. Weights, API key, nginx
and tunnel are untouched. `model start/stop` still requires the login password.

## 7. Final state

* Service stopped; port 8000 released; both GPUs 18 MiB.
* Profile left at `auto`; API key, model ID, nginx and tunnel unchanged.
* Snapshot and tmpfs entries deleted on stop.
* Repo commit and push recorded in `git log` on `main`; remote and local in sync.
