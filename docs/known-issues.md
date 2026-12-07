# Known issues and limitations

## Engine-level

### `reasoning_effort=off` returns HTTP 500

The Qwen4 chat template rejects `enable_thinking=true` together with
`reasoning_effort=off`, and llama-server always sets `enable_thinking` for this
template. Any request with `"reasoning_effort": "off"` fails with:

```
Jinja Exception: Conflicting thinking settings: enable_thinking=true with reasoning_effort=off
```

**Use `low`, `high` or `xhigh`.** The deployment pins `--reasoning-effort low`.

Practical consequence: reasoning cannot be switched off, so "fast mode" is not
available. Measured cost: with reasoning on (`low`) decode is 88–94 tok/s vs
95–96 tok/s without, and the reasoning tokens are billed as output tokens.

### Tool calling needs reasoning on

With thinking effectively disabled (which only happens by omitting
`reasoning_effort` and passing `enable_thinking=false`), the model frequently
returns only one of two requested tools, or none. With `reasoning_effort` set to
`low` or `high`, a two-tool prompt succeeded 9/9 times.

### Draft KV cache is F16 by default

The MTP context does **not** inherit `-ctk/-ctv`. Override with
`--spec-draft-type-k` / `--spec-draft-type-v` (see `experiments/128k-mtp`).
Measured saving at 128K: F16 → Q8_0 is 160 MiB, F16 → Q4_0 is 240 MiB.

## Deployment-level

### 128K context and MTP: now loads, still below target speed

With *default* parameters, `-c 131072` plus MTP still fails at the last MTP
compute allocation (294.63 MiB). It now loads with `--spec-draft-type-k/v q8_0
--spec-draft-n-ubatch 64` and either a reduced main KV (Q8-K/Q4-V or Q4/Q4) or a
smaller main ubatch. Details and the full component table:
`docs/vram-breakdown.md` and `experiments/128k-mtp/README.md`.

Measured at ~106K prompt tokens: 67–69 tok/s with MTP, 49 tok/s without. The
remaining gap to 100 tok/s is MTP acceptance (~50% on neutral prose), not prefill.
A configuration that loads with less than ~0.5 GiB free still crashes on the
first decode in the CUDA/cuBLAS workspace allocation.

### Power limit cannot be changed without root

`nvidia-smi -pl` requires root. On this card the minimum limit is also the current
limit (150 W), so a 90/120 W sweep is impossible regardless of privileges.

### CPU package power is not readable

RAPL counters are root-only on this host, so no CPU energy numbers are reported.
The energy-per-token figures in `performance.md` are GPU-board estimates. The
2026-12-08 128K task measured 143.4 W average GPU power and 2.19 Wh total for
~105K prefill tokens + 512 output tokens.

### Vision input is not wired up

The GGUF repo ships `mmproj-Qwen4-35B-A3B-BF16.gguf`, but llama.cpp's multimodal
projector support at this version covers the Qwen3-VL family; the Qwen4 vision
tower is not handled by `llama-mtmd` here. The deployment is text-only.

### Engine build has no commit id *in the binary*

The binary prints `commit unknown` because it was built from a tarball. The source
commit has been identified as `aace1f59402c58ada651eb08b736b2edaac597d0` by
SHA-256 matching three upstream files; see `third_party/README.md`. The tarball
and binary hashes are recorded there, so the build is reproducible.

### Hugging Face mirror truncation

The mirror used during the original download produced a **concatenated** file that
still opened in a lenient GGUF reader. Always run `scripts/verify-gguf.py` after
downloading (it checks tensor count and that every tensor offset is inside the
file).

## Not verified

* ~~A real OpenCode client session~~ — tested with OpenCode v2.4.5: chat,
  streaming, tool call, tool result round-trip and multi-turn all passed. See
  `docs/opencode-compat.md`. Explicit `reasoning_effort=off` still returns 500.
* Long-running (multi-hour) soak; the soak test ran ~90 s of continuous traffic.
* Behaviour with a second concurrent user doing something other than inference on
  the same card.
