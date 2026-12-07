# Rejected options — and why

Each of these was checked against the vendor's own documentation/source at the time
of the deployment, not against community benchmarks.

## vLLM 0.30.0 (already installed on the host)

The official Qwen4-35B-A3B recipe targets a single GPU holding **39.7 GB of FP8
weights** (60 GB including the n-gram table, which can be moved to host RAM). A
16 GB card cannot hold the dense path at all, and vLLM's CPU offload path for MoE
experts is not what the recipe supports. **Rejected: does not fit.**

## SGLang, "paged experts on a 16 GB GPU" recipe

This is the closest match on paper: 30 of 256 experts resident, 24 GiB host-RAM
budget for the rest. Two blockers:

* The cookbook states **"Validation on a physical 16 GB GPU is pending."**
* The same section says one request can use **16,384 tokens of KV cache**, which is
  an eighth of the 128K requirement.

The recipe also needs Marlin for NVFP4 experts and FlashInfer for the GDN path,
i.e. a different Python environment than the one present. **Rejected: unvalidated
and context-limited.**

## Basalt 0.7.x + `.basalt` packs

`jesdga/Qwen4-35B-A3B-Basalt` is a single 32 GiB file: NVFP4 calibrated experts,
int8 dense, IQ4_NL n-gram table, quantized DFlash2 + MTP drafters, vision tower.
It is explicitly built for sm_120 and the docs say a 16 GB card keeps the
non-fitting experts in RAM.

Rejected because:

* average ~4.7 bpw over the language model — a larger download than the GGUF route
  and more of it has to live in RAM on a 16 GB card, i.e. more PCIe traffic per token;
* the n-gram table is **IQ4_NL, not BF16**, which conflicts with the requirement to
  keep the n-gram embedding at BF16;
* the engine is a young fork (v0.7.1 released 2026-12-06, i.e. the day before this
  deployment) whose numerical output and KV behaviour could not be independently
  verified within the available time.

## EXL3 (ExLlamaV3) 2.67 bpw

`Mia-AiLab/Qwen4-35B-A3B-EXL3-16GB` is 12.99 GiB GPU-resident and is the
best-documented 16 GB fit. Upstream reports KLD 0.0388 vs BF16 and 94.3% top-1.

Rejected because ExLlamaV3's support for the Qwen4 GDN + sparse-attention hybrid,
and its behaviour on a 16 GB Blackwell card specifically, could not be verified;
and because KV cache formats / long-context behaviour were unknown for this
architecture. It remains the best alternative if the GGM path is abandoned — see
`HANDOVER.md`.

## Unsloth / bartowski GGUFs

Standard `UD-IQ*` quants exist. They are quantitatively simpler (uniform per-tensor
types) and the GSQ-RCO build at the same size keeps more of the BF16 behaviour
according to its model card. Not benchmarked here; kept as a fallback.

## Speculative decoding alternatives

* **DFlash2** (block drafter, RadixArk): SGLang-only in its published form; Basalt
  ships it. Not usable with llama.cpp.
* **MTP** (in-checkpoint): supported by llama.cpp (`--spec-type draft-mtp`) and is
  what this deployment uses.
* `--spec-synth-len` / `--spec-synth-rates` exist in this build (synthetic
  acceptance simulation) but were not used — they would be a benchmark shortcut,
  not a speed-up.
