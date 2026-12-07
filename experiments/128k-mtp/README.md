# 128K context + MTP speculative decoding on a 16 GB card

Status: **in progress — not concluded**. The earlier claim "128K and MTP cannot
coexist" was made after testing *default* parameters only and is not proven.

## What was verified (source + CLI, this engine build)

| Question | Answer | Where verified |
|---|---|---|
| Does the draft (MTP) context inherit the main KV type? | **No.** `result.cache_type_k/v = params_spec.cache_type_k/v`, and `common_params_speculative_draft::cache_type_k` defaults to **F16**. | `common/speculative.cpp:3189`, `common/common.h:345` |
| Can the draft KV type be changed? | Yes: `--spec-draft-type-k` / `-ctkd`, `--spec-draft-type-v` / `-ctvd`. Allowed values are the same as the main cache. | `common/arg.cpp:4173-4195` |
| Can the draft ubatch be shrunk separately? | Yes: `--spec-draft-n-ubatch N` (default 0 = inherit). Help text: "use a smaller value to spare VRAM". | `common/arg.cpp`, `common/speculative.cpp` (`if (params_spec.n_ubatch > 0) result.n_ubatch = …`) |
| Can the draft experts live in RAM? | Yes: `--spec-draft-cpu-moe`, `--spec-draft-n-cpu-moe N`, plus `--spec-draft-override-tensor`. | `common/arg.cpp` |
| Can the main model's MoE experts be moved to CPU selectively? | Yes: `--n-cpu-moe N`, `-ot/--override-tensor` with a backend buffer type. | `common/arg.cpp` |

Because the main model runs with `-ctk q8_0 -ctv q8_0` while the draft runs F16,
there is an unexplored saving of roughly half the draft KV cache, plus whatever the
draft ubatch shave gives. That is the main remaining lever.

## Measured so far

| Config | Effective ctx | Result |
|---|---|---|
| `-c 131072`, Q8_0 KV, `--spec-type draft-mtp` (defaults) | — | **OOM** while creating MTP compute buffers: `allocating 294.63 MiB ... cudaMalloc failed: out of memory` |
| Same, `-c 65536` | 65536 | loads, 14.6 GB VRAM |
| No speculation, `-c 131072` | 131072 | loads, 14.9 GB VRAM |

GPU-side accounting measured through `nvidia-smi` (not from engine logs — the
per-buffer breakdown lines exist in `src/llama-model.cpp:2154`,
`src/llama-context.cpp:907`, `src/llama-memory-recurrent.cpp:155` but have not been
captured yet).

## Next steps (ordered by expected value per risk)

1. Capture the full buffer breakdown for the failing 128K+MTP start:
   `-lv 2` plus grep for `buffer size`, `KV self size`, `RS buffer`.
   Produce the per-component table the task asked for.
2. Retry 128K+MTP with `--spec-draft-type-k q8_0 --spec-draft-type-v q8_0`
   → halves draft KV.
3. Add `--spec-draft-n-ubatch 64/128/256` → shrinks draft compute buffers.
4. If still short: `--spec-draft-cpu-moe` (moves draft experts to RAM) — the
   n-gram table already lives in RAM, so RAM is not the constraint (peak cgroup
   memory was 9.6 GiB against a 64 GiB cap).
5. Only if all of the above fail: reduce `-c` deliberately, and document the
   exact shortfall in MiB rather than calling it "16 GB is not enough".

## Files here

- `probe-ladder.sh` — re-runs the context ladder probe and logs VRAM per step.
- `results/` — raw outputs, appended as experiments run.
