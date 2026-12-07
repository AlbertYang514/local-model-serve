# Continuation report — 2026-12-08

This report covers the work done after the initial import
(`b810b2d5a8423e8e76d6876bfe807176cef70cc6`). It is deliberately explicit about
what was measured, what was not, and what would need the owner's approval.

## 1. State found at handover

* Git: `main` at `b810b2d`, clean working tree, remote in sync. The repo is a
  generalised copy of production, not the production script itself.
* Production: user unit `qwen4-api.service` **inactive**; port 8000 free; GPU 0
  (RTX 5060 Ti) at 18 MiB, GPU 1 (RTX 5090 D v2) at 18 MiB. The reverse tunnel
  and nginx were running.
* Production launcher is `/home/<user>/apps/qwen-api/serve.sh` with hard-coded
  local paths; it is functionally the old 64K + MTP profile. The repo's
  `scripts/serve.sh` reads `/etc/model-serve/model-serve.env`, which **does not
  exist on the host** — the repo is a template, not what production runs.
* `/usr/local/sbin/model-start|model-stop` are root-owned and password-gated as
  designed. `sudo` requires a password in this session; no credential caching or
  bypass was used.
* The engine tarball had no commit id in the binary.
* The public endpoint returns JSON 503 with a valid key while the service is
  stopped, and 404 for missing/invalid keys. Verified without printing the key.

## 2. VRAM breakdown

Full table: `docs/vram-breakdown.md`. Key numbers at 128K:

| Component | MiB |
|---|---:|
| Main weights + MTP | 12812.46 |
| Main KV (Q8/Q8) | 1360 |
| Indexer KV | 340 |
| Recurrent state | 69.81 |
| Main compute | 571.20 |
| MTP KV (F16) | 320 |
| MTP compute | 294.63 (the failing allocation) |
| `h_nextn` | 64.03 |
| CUDA runtime/context residual | ~180 |

The default 128K + MTP OOM is the **MTP compute buffer (294.63 MiB)**, but the
root cause is the total budget. Loads that leave less than ~500 MiB free succeed
at load and crash in the first decode (cuBLAS/CUDA-graph workspace).

## 3. 128K + MTP

Fit is solved. A stable configuration:

```
-c 131072 -ctk q8_0 -ctv q4_0 \
--spec-type draft-mtp --spec-draft-n-max 2 \
--spec-draft-type-k q8_0 --spec-draft-type-v q8_0 \
--spec-draft-n-ubatch 64
```

It loads at 15.5–15.75 GiB, passes a 120K recall test, and serves a ~105K-token
prompt. Measured decode with 3 repeats: **66.5 tok/s median** (min 65.8). The
faster Q4/Q4 main-KV variant reached 69.3 tok/s in one run. Full Q8/Q8 KV with
main ubatch 128 reached 64.2 tok/s and prefill 1536 tok/s.

**The 100 tok/s target is not met at 128K.** Short context with MTP is
121–159 tok/s; depth sweep: 119 / 101 / 87 / 66.5 at 8K / 32K / 64K / ~106K.
No-MTP: 91 / 76 / 63 / 49. MTP acceptance is ~50% on neutral prose at depth, but
the earlier "acceptance is the bottleneck" conclusion was based on step
arithmetic, not profiling. Decode also falls with MTP off, so this remains an
open profiling question.

## 4. Candidate configurations

| Profile | Main KV | Draft KV | Decode @106K | Prefill | Trade-off |
|---|---|---|---:|---:|---|
| A (quality-first) | Q8-K/Q4-V | Q8 | 66.5 | 2294 | main K keeps Q8; missing FA kernel for mixed KV |
| B (fastest) | Q4/Q4 | Q8 | 69.3 (single) | 2301 | lower main KV precision; needs quality sign-off |
| C (full Q8) | Q8/Q8 | Q4 | 64.2 | 1536 | no KV precision loss; much slower prefill |
| Old production | Q8/Q8 | F16 | 64K only | ~2400 | does not fit 128K + MTP |

A and B both passed long-context recall. B was not re-validated on the owner's
real workloads.

## 5. Energy

120K task with profile A: 143.4 W average GPU power (peak 151.6 W), 2.19 Wh for
~105K prefill tokens + 512 output tokens; ~0.57 Wh per 1K decode tokens; ~0.47
output tokens/J. CPU package power is root-only (RAPL), so these are GPU-board
figures. Minimum power limit is 150 W; no 90/120 W sweep is possible.

## 6. Quality and tool calls

* Capability suite with profile A: Chinese math, English reasoning, code repair,
  strict JSON, 120K recall all passed (5/5 of those).
* The synthetic **two-tool parallel** call is unreliable: 0–5/9 across
  production-like and new configs. It is not a new regression and the earlier
  "9/9" claim could not be reproduced. Treat it as a model/prompt limitation, not
  a server bug.
* Real OpenCode v2.4.5: single tool call (`read`), argument parsing, tool result
  round-trip, multi-turn and streaming all passed. See `docs/opencode-compat.md`.
* `reasoning_effort=off` is fixed by the deployment template
  (`config/chat-template-qwen4.jinja`): HTTP 200 with thinking disabled.
  `enable_thinking=false` also returns 200 without reasoning. OpenCode v2.4.5
  does not send `reasoning_effort` by default and works.

## 7. Engine reproducibility

Source commit identified: **`aace1f59402c58ada651eb08b736b2edaac597d0`**.
Three files hash-match upstream raw at that commit; tarball SHA-256 and binary
SHA-256 are recorded in `third_party/README.md`. No need to upgrade the
production engine.

## 8. Code changes

* `scripts/serve.sh`: `ctx.probe` now stores a fingerprint over GPU UUID, model
  and engine file identity, engine version, KV types and speculation parameters,
  plus the VRAM measured at probe time. A mismatch or insufficient free VRAM
  forces a re-probe. The probe path cleans up its child process.
* `config/model-serve.env`: documented the 128K profile, n-max trade-off and the
  `GPU_CACHE_HEADROOM_MIB` knob.
* Docs: new `docs/vram-breakdown.md`, `docs/opencode-compat.md`, this report;
  updated `README`, `HANDOVER`, `performance`, `known-issues`, `architecture`,
  `third_party`, and `experiments/128k-mtp`.
* Bench raw results added under `bench/results/` (`tp-exp-*`, `cap-exp-*`).
* An experimental engine build with `q8_0-q4_0` FA kernels was built outside the
  repo and measured: 68.35 vs 67.7 tok/s at ~106K (+~1%). Not deployed.

## 9. Production deployment proposal

**Nothing has been deployed.** The production service remains stopped; the
tunnel and nginx are untouched; the 5090 D v2 stayed at 18 MiB.

To adopt profile A:

1. Copy the new launcher logic and the verified flag set into the production
   `serve.sh` (or create `/etc/model-serve/model-serve.env` and switch the unit to
   the repo template).
2. Set `KV_TYPE_K=q8_0`, `KV_TYPE_V=q4_0`, `SPEC_N_MAX=2`,
   `SPEC_DRAFT_TYPE_K/V=q8_0`, `SPEC_DRAFT_N_UBATCH=64`,
   `CTX_LADDER="131072 114688 98304 65536"`.
3. Delete the old `ctx.probe` (old format is invalidated automatically).
4. `model stop` / `model start`, then run the long-context recall and a tool
   call. Rollback is the current hard-coded 64K profile.

This changes the production KV precision and is therefore a decision for the
owner, not an automatic migration.

## 10. Limitations and untested items

* 100 tok/s at 64K/128K: **not achieved**.
* Two-tool parallel call: unreliable (0–5/9); sequential agent tool use works.
* `reasoning_effort=off`: fixed in production by the patched template; the bare
  engine without the template still returns 500.
* CPU package energy: not measurable without root.
* Power-limit sweep: impossible, hardware minimum is 150 W.
* Vision: not supported by this engine build.
* Soak > 1 hour and a second GPU user: not tested in this session.
* Profile B (Q4/Q4) long-context quality on real workloads: not yet approved.

## 11. Privileged operations needed from the owner

None were executed. If the owner approves deployment, the only privileged
actions are the normal `model stop` / `model start` password prompts and copying
the approved launcher/config into the protected production paths. No sudoers,
PAM, systemd isolation or GPU power-limit changes are proposed.

## 12. Addendum — 1-hour stability and near-128K boundary

* Near-128K boundary with real tokenizer counts: 120,035 / 126,020 / 130,835
  prompt tokens all returned the correct needle with MTP on. A 130,856-token
  prompt generated 216 tokens, filled exactly 131,072, and stopped with
  `finish_reason=length` (no OOM, no crash). A 131,420-token prompt returned an
  explicit HTTP 400.
* 1-hour mixed load: 1086 requests, 7 errors, max VRAM 15793 MiB, min free 518 MiB, max cgroup memory 9.58 GiB, 5090D max 18 MiB, GPU avg 95.0 W.
* Raw: `bench/results/stability-profileA.json`,
  `bench/results/boundary-profileA.json`. 32K/64K medians in this soak used
  96-token answers, so they are not directly comparable to the 512-token depth
  sweep; the latter remains the performance acceptance table.
