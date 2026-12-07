# Known issues and limitations

## Engine-level

### `reasoning_effort=off` — fixed by a patched chat template

The model's embedded Qwen4 Jinja template raises when it sees
`enable_thinking=true` together with `reasoning_effort=off`. llama-server sets
`enable_thinking` for this template, so the bare engine returns HTTP 500.

The repository now ships `config/chat-template-qwen4.jinja`, a copy of the model
template with one minimal change: an explicit `reasoning_effort=off` disables
thinking instead of raising. Production passes it with
`--chat-template-file`. Verified with the same engine build:

| Request | Result |
|---|---|
| `reasoning_effort=off` | HTTP 200, no `reasoning_content`, content correct |
| `enable_thinking=false` | HTTP 200, no `reasoning_content` |
| `reasoning_effort=low` | HTTP 200, `reasoning_content` present |

Without the template file the engine still returns 500; the fix is a deployment
artifact, not an upstream engine change. The file is Apache-2.0 model content,
with the modification noted in `third_party/README.md`.

### Tool calling is model-limited, not parser-limited

Verified with the production engine and the patched template:

* Single tool call, argument parsing, tool result round-trip and a two-turn
  sequential workflow (`get_weather` → result → `search_web`) all work.
* The model does **not** reliably emit two tool calls in one assistant message.
  The synthetic parallel-two-tool prompt passed 0–5/9 across production-like and
  Profile A configurations. All runs returned `finish_reason=tool_calls` with one
  well-formed call; no parser error was observed.
* A fresh prompt explicitly asking for `search_web` still sometimes selected
  `get_weather`, which is a model tool-selection limitation.
* Do not hard-code prompts to force 9/9. Real agent workflows should call tools
  sequentially and feed results back.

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

Measured at ~106K prompt tokens: 66.5 tok/s median with MTP, 49 tok/s without.
MTP acceptance is ~50% on neutral prose, but the earlier claim that acceptance is
the main cause of the depth slowdown is **not proven**: decode also falls with MTP
off, and no kernel-level profiling has separated attention, KV, MoE and verifier
costs. A configuration that loads with less than ~0.5 GiB free still crashes on
the first decode in the CUDA/cuBLAS workspace allocation.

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
  `docs/opencode-compat.md`. Explicit `reasoning_effort=off` is supported by the
  patched deployment template.
* Long-running (multi-hour) soak; the soak test ran ~90 s of continuous traffic.
* Behaviour with a second concurrent user doing something other than inference on
  the same card.
