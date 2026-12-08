> **2026-12-08:** production now runs the Auto Profile supervisor described at the end of this document. The earlier Profile A / 128K-only sections are kept as measurement history.

# Production deployment — Profile A

Status: **staged and validated on an isolated instance; the password-gated
production start is the remaining step.**

## Configuration

| Item | Value |
|---|---|
| Model | Qwen4-35B-A3B GSQ-RCO Q2_K_XL, n-gram BF16 |
| GPU | RTX 5060 Ti 16 GB, full UUID in the machine-local env file |
| Context | 131072 default |
| Main KV | K `q4_0`, V `q4_0` (current profile; earlier 121–159 measurements used Q8_0 K/Q4_0 V) |
| MTP | on, `--spec-draft-n-max 2` |
| MTP KV | `q4_0 / q4_0` (current profile; earlier measurements used Q8_0) |
| MTP draft ubatch | 64 |
| Reasoning | `low` by default; patched template makes `off` valid |
| Power limit | unchanged at 150 W |
| Slot policy | `--parallel 1`, other requests queue |
| RAM | systemd `MemoryMax=64G`, `MemorySwapMax=0` |

## Files and hashes

Production files are copied deliberately from the repository; they do **not**
auto-update from the Git working tree. The machine-specific env file and key are
never committed.

| Production file | SHA-256 | Notes |
|---|---|---|
| `$SERVE_HOME/serve.sh` | `3bd9ec39a8c09c836d7c3292549507034303e364be0cc06baa9ff172ee2f12a3` | copy of `scripts/serve.sh` |
| `$SERVE_HOME/model-serve.env` | `d1379099b2875e7ddaf643b176eb7d49a966c65c77fe8ca021f91ca036600fdd` | mode 600, machine-local, not in Git |
| `$SERVE_HOME/chat-template-qwen4.jinja` | `38b57388ac2e2d18f6ed38d5366e7cc8210d1d8376e390404ea5eddd675a34f7` | patched template |
| `~/.config/systemd/user/qwen4-api.service` | `1ba7f51cdc0f9b7ca0bb49c0b470fb98d4c5c156a7b0e89af27f5e016a8452a5` | adds `MODEL_SERVE_ENV` |
| `~/.local/bin/model` | `0cb737ea772708b92c932551fd9c5edc195a866651f9f27636b90a0e406f4a36` | prints runtime status after start |
| `/usr/local/sbin/model-start` | `261a701d6eb3a82c7b0bda0ad34bc247f37763f53292ac8d9bbf1fb27190ea9f` | unchanged root-owned |
| `/usr/local/sbin/model-stop` | `cf0c777d7781297650309af36390d88b2162c24b81cde762ce5d9444e2bf082e` | unchanged root-owned |

Repository commit for this deployment: `0351b527caf7bfea17c21175fc803ba1cfeb38f8`.

The repository files that correspond to the production copies are
`scripts/serve.sh`, `scripts/model`, `config/chat-template-qwen4.jinja` and
`config/systemd/local-model-serve.service`.

## Backups

| Backup | SHA-256 |
|---|---|
| `serve.sh.bak-20261208-64k` | `f7ea2307fc64f4e6846088c4bcfa974bc93dd4efb6cce1c6062f16a4561f26ef` |
| `qwen4-api.service.bak-20261208` | `37e291d264fd77f99c087cdaa8bfdf66cf97fa5d2025fe572f7a6cd6849a4403` |
| `ctx.probe.bak-20261208` | old plain `65536` format; new launcher ignores it |

## Startup display

`model start` prints the existing readiness block (base URL, model id, local
URL, PID, VRAM) and then the runtime block from `runtime.status`:

```
runtime  :
  model=qwen4-35b-a3b
  ctx=131072
  mtp=on
  spec=--spec-type draft-mtp ...
  kv=q4_0/q4_0
  template=/home/<user>/apps/qwen-api/chat-template-qwen4.jinja
  base_url=<public-base-url>
  state=ready
```

The API key is never printed. If the context had to be degraded, `ctx=` shows
the actual value and the journal contains the probe result; the launcher prints a
`re-probing` / `probed` line instead of silently reusing an old value.

## Permission boundary audit

* `model` still runs `sudo -k` before and after `sudo -v`, so every start/stop
  needs the password; the credential cache is not reused.
* The root scripts are root-owned (`/usr/local/sbin/model-start|model-stop`, 755).
  The sudoers file is root:root 440. `sudo -n true` fails, as intended.
* Neither root script `source`s, `eval`s or executes a user-writable script as
  root. They call `systemctl --user` as the service user, which runs the user unit
  as that user, not as root.
* The unit's `ExecStart` is user-writable, but it is a **user** unit and executes
  as the user. It does not grant root.
* `NoNewPrivileges=yes`, `DevicePolicy=closed`, the `/dev/nvidia*` allow-list,
  `MemoryMax=64G`, `MemorySwapMax=0` are unchanged.
* The only root file writes are to the hard-coded production directory
  (`chmod 600` on the key, backups) and the fixed `pkill` pattern in
  `model-stop`. The `pkill` pattern could match a user process that fakes the
  server command line and kill it as root; this is a low-risk denial-of-service,
  not privilege escalation. A minimal hardening would be
  `pkill -u <service-user> -f 'llama2/build/bin/llama-server'`; it has **not** been
  applied because it changes a root-owned script and needs owner approval.

## Rollback

No root action is needed to roll back the user service; the files are owned by
the service user.

```bash
model stop
cp $SERVE_HOME/serve.sh.bak-20261208-64k $SERVE_HOME/serve.sh
cp ~/.config/systemd/user/qwen4-api.service.bak-20261208 \
   ~/.config/systemd/user/qwen4-api.service
cp $SERVE_HOME/ctx.probe.bak-20261208 $SERVE_HOME/ctx.probe
systemctl --user daemon-reload
model start
```

This restores the previous 64K + MTP launcher and unit. The old `ctx.probe`
(`65536`) is only meaningful to the old launcher; the new launcher invalidates
it by fingerprint.

## Verification checklist

See `docs/continuation-report.md` for measured results. Items that require the
owner's password-gated start are marked there; everything that could be tested on
an isolated instance (boundary, 1-hour soak, OpenCode client) was tested.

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
