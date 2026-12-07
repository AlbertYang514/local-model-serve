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

## Deployment-level

### 128K context and MTP conflict

With default parameters, `-c 131072` plus `--spec-type draft-mtp` fails to allocate
the MTP compute buffers (needs ~295 MiB more than is free). 64K + MTP works.
Whether this is fundamental or just a default-parameter problem is **open** — see
`experiments/128k-mtp/README.md` and `HANDOVER.md`.

### Power limit cannot be changed without root

`nvidia-smi -pl` requires root. On this card the minimum limit is also the current
limit (150 W), so a 90/120 W sweep is impossible regardless of privileges.

### CPU package power is not readable

RAPL counters are root-only on this host, so no CPU energy numbers are reported.
The energy-per-token figures in `performance.md` are GPU-board estimates.

### Vision input is not wired up

The GGUF repo ships `mmproj-Qwen4-35B-A3B-BF16.gguf`, but llama.cpp's multimodal
projector support at this version covers the Qwen3-VL family; the Qwen4 vision
tower is not handled by `llama-mtmd` here. The deployment is text-only.

### Engine build has no commit id

llama.cpp was built from a source tarball (`v1.1.1-dev`, `commit unknown`). For a
reproducible rebuild, clone a tagged commit instead of downloading the tarball.

### Hugging Face mirror truncation

The mirror used during the original download produced a **concatenated** file that
still opened in a lenient GGUF reader. Always run `scripts/verify-gguf.py` after
downloading (it checks tensor count and that every tensor offset is inside the
file).

## Not verified

* A real OpenCode client session (the API surface it uses was tested, the client
  itself was not available).
* Long-running (multi-hour) soak; the soak test ran ~90 s of continuous traffic.
* Behaviour with a second concurrent user doing something other than inference on
  the same card.
