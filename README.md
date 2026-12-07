# local-model-serve

A small, quiet, self-hosted inference service for one big model on one consumer
GPU — with a one-command lifecycle, a hard memory budget, strict GPU isolation, and
an OpenAI-compatible API behind an SSH tunnel and nginx.

It was built for a specific situation: a 35B-parameter mixture-of-experts model
(Qwen4-35B-A3B) that has to run on a **single 16 GB Blackwell card**, serve real
agent workloads with tool calling and long context, never touch the second GPU in
the box, and stop cleanly when not in use.

This repository contains the deployment as it actually runs, the measurements it
was accepted on, and the parts that did **not** work.

## What it is not

* Not a framework or a wrapper library. It is a set of scripts, a systemd unit,
  nginx templates and benchmark tools around an upstream inference engine.
* Not tuned for throughput. It serves one request at a time on purpose; other
  requests queue.
* Not complete. Two acceptance targets were missed (see *Limitations*).

## Hardware

Verified on:

| Component | Value |
|---|---|
| GPU | RTX 5060 Ti 16 GB (Blackwell, sm_120), driver 595.112.07 |
| Second GPU | present on the host, **never used** by this service |
| CPU | Ryzen 9 9950X (16C/32T) |
| RAM | 123 GiB, service capped at 64 GiB with no swap |
| OS | Ubuntu 24.04 |
| CUDA toolkit | 13.0 |

Minimum: one Blackwell card with ≥ 16 GB VRAM, 64 GiB RAM, ~90 GB disk for
weights plus build.

## Model and engine

| Item | Value |
|---|---|
| Model | `Qwen/Qwen4-35B-A3B` (Apache-2.0) |
| Build | `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF`, **Q2_K_XL** (3.00 bpw, 12.96 GB on GPU) |
| N-gram table | `ngram/Qwen4-35B-A3B-ngram-BF16.gguf`, 40.96 GB, kept in system RAM |
| Engine | [llama.cpp](https://github.com/ggml-org/llama.cpp), commit `aace1f59`, built as `1.1.1-dev`, CUDA sm_120 |
| Speculation | in-checkpoint MTP (`--spec-type draft-mtp`) |

Other engines were evaluated and rejected with reasons in
[`docs/rejected-options.md`](docs/rejected-options.md): vLLM needs ~40 GB of
weights; SGLang's 16 GB recipe is unvalidated and caps a request at 16K tokens;
Basalt and EXL3 packs could not be verified in time and the Basalt pack does not
keep the n-gram table at BF16.

Supported so far: **Qwen4-35B-A3B only**. The scripts take a model file and an
alias, so another GGUF with a compatible chat template would work, but nothing
else has been tested.

## Install

```bash
# 1. engine
git clone https://github.com/ggml-org/llama.cpp /opt/model-serve/llama.cpp
git -C /opt/model-serve/llama.cpp checkout <tag>          # pin it
sudo scripts/build_llama.sh /opt/model-serve/llama.cpp

# 2. weights (~96 GB)
HF_ENDPOINT=https://huggingface.co scripts/fetch-model.sh Q2_K_XL /data/models/qwen4-gsq

# 3. configuration
sudo mkdir -p /etc/model-serve
sudo cp config/model-serve.env /etc/model-serve/model-serve.env
sudo chmod 600 /etc/model-serve/model-serve.env
sudoedit /etc/model-serve/model-serve.env     # set GPU_UUID, paths, alias

# 4. API key
scripts/gen-api-key.sh /opt/model-serve/api.key

# 5. systemd unit (user-level, deliberately not enabled at boot)
cp config/systemd/local-model-serve.service ~/.config/systemd/user/
systemctl --user daemon-reload

# 6. lifecycle commands, with a password prompt on every use
sudo install -o root -g root -m 0755 scripts/model-start /usr/local/sbin/model-start
sudo install -o root -g root -m 0755 scripts/model-stop  /usr/local/sbin/model-stop
sudo install -o root -g root -m 0440 config/sudoers.model-commands /etc/sudoers.d/model-commands
sudo visudo -c
install -m 0755 scripts/model ~/.local/bin/model
```

## Configuration

Everything lives in one environment file, `/etc/model-serve/model-serve.env`
(template: [`config/model-serve.env`](config/model-serve.env)). The important
knobs:

| Variable | Meaning |
|---|---|
| `GPU_UUID` | full UUID of the card to use. Never an index. |
| `MODEL_FILE` | main GGUF split 1 of 2 |
| `CTX_LADDER` | context sizes tried at startup, first that loads wins |
| `SPEC_ENABLED`, `SPEC_N_MAX` | MTP on/off and draft length |
| `SPEC_DRAFT_TYPE_K/V` | draft KV type, F16 by default, **not inherited** |
| `THREADS` | CPU threads; keep below physical core count |
| `API_KEY_FILE` | 600-mode file with the 64-hex key |

The launcher prints the context size it settled on and caches it in
`ctx.probe`; delete that file (or set `QWEN4_FORCE_PROBE=1`) to re-probe. The
cache is fingerprinted over GPU UUID, model/engine file identity, KV types and
speculation parameters, so changing any of those re-probes automatically. It also
re-probes when current free VRAM is below the cached requirement plus
`GPU_CACHE_HEADROOM_MIB`.

## Start and stop

```bash
model start     # asks for your password, starts the unit, waits for /v1/models
model stop      # asks for your password, stops it, verifies the port is released
```

Both are idempotent. `model start` refuses to run if the GPU already holds more
than `GPU_MEM_GUARD_MIB`, or if the port is taken. Neither command touches the
tunnel or nginx.

Status and logs are plain systemd:

```bash
systemctl --user status local-model-serve
journalctl --user -u local-model-serve -f
```

## Using the API

```bash
export OPENAI_BASE_URL=http://127.0.0.1:8000/v1
export OPENAI_API_KEY=$(cat /opt/model-serve/api.key)

curl -s "$OPENAI_BASE_URL/models" -H "Authorization: Bearer $OPENAI_API_KEY"

curl -s "$OPENAI_BASE_URL/chat/completions" \
  -H "Authorization: Bearer $OPENAI_API_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"qwen4-35b-a3b","stream":true,
       "chat_template_kwargs":{"reasoning_effort":"low"},
       "messages":[{"role":"user","content":"Explain speculative decoding."}]}'
```

`reasoning_effort` accepts `low`, `high`, `xhigh` and `off`. The model's
embedded template rejects `off`; the deployment passes
[`config/chat-template-qwen4.jinja`](config/chat-template-qwen4.jinja) to make it
disable thinking cleanly. See [`docs/known-issues.md`](docs/known-issues.md).
Streaming, tool calling, `response_format={"type":"json_object"}`, multi-turn and
`reasoning_content` all work.

Public exposure is optional: [`config/nginx/`](config/nginx) has a vhost that
adds TLS, a single bearer key, rate limiting, SSE pass-through and a JSON 503 when
the model is stopped, plus [`config/templates/`](config/templates) for the reverse
SSH tunnel.

## Performance (measured here, not theoretical)

| Workload | Value |
|---|---|
| Decode, short context, no speculation | 95–96 tok/s |
| Decode, short context, MTP on | 110–148 tok/s |
| Decode at 32K / 64K / 131K | 74 / 62 / 46 tok/s |
| Prefill | ~2,400–2,950 tok/s |
| TTFT, short prompt | ~0.05–0.2 s |
| TTFT, 131K prompt | ~45 s |
| VRAM at 131K context | 14.9 GB of 16.3 GB |
| Concurrent clients 1 / 2 / 4 | 102 / 105 / 109 tok/s aggregate (queued) |

Full tables and raw JSON: [`docs/performance.md`](docs/performance.md),
[`bench/results/`](bench/results).

**2026-12-08 continuation.** 128K context now coexists with MTP by reducing the
draft KV cache and the main KV footprint. Measured decode: 119 / 101 / 87 / 66.5
tok/s at 8K / 32K / 64K / ~106K prompt depth; short-context MTP reaches 121–159
tok/s. 128K + MTP still misses the 100 tok/s target, and 128K without MTP remains
~49 tok/s. The per-buffer VRAM breakdown is in
[`docs/vram-breakdown.md`](docs/vram-breakdown.md).

**Near-128K boundary and 1-hour soak (Profile A).** With real tokenizer counts,
120,035 / 126,020 / 130,835-token prompts all returned the correct needle with MTP
on. A 130,856-token prompt generated 216 tokens, filled exactly 131,072, and
stopped with `finish_reason=length`; a 131,420-token prompt returned HTTP 400. A
61-minute mixed load (1086 requests, short/32K/64K/120K/130K, tools, cancellation,
3-client queuing) had 0 server errors, max VRAM 15,793 MiB (518 MiB free), cgroup
peak 9.58 GiB, and the second GPU stayed at 18 MiB. The 7 non-OK records were
model tool-selection misses, not server failures.

## Limitations

* **100 tok/s sustained decode is workload- and depth-dependent.** It is met on
  short context with MTP (121–159 tok/s) and at 32K (~101 tok/s), but not at 64K
  (~87) or ~106K (~66.5). Without MTP, neutral short-context decode is 95–96.
* **128K + MTP now loads** with a reduced draft cache and either Q4/Q4 main KV or
  a smaller main ubatch. It is stable but decodes at ~67–69 tok/s. With default
  parameters it still OOMs at the MTP compute buffer; see
  [`experiments/128k-mtp`](experiments/128k-mtp) and
  [`docs/vram-breakdown.md`](docs/vram-breakdown.md).
* The card's minimum power limit equals its current limit (150 W), so no
  low-power tuning was possible.
* CPU energy is not measurable without root; energy-per-token figures are estimates.
* Vision input is not supported by this engine build.
* Text-only, single model, no embeddings, no batching.

## Layout

```
scripts/     engine build, model fetch, launcher, model start/stop, key + nginx rendering
config/      env template, systemd unit, sudoers, nginx templates, tunnel template
bench/       throughput / capability / concurrency / soak tools + raw results
docs/        architecture, deployment report, performance, quantization, rejected options
experiments/ unfinished work, with the exact state it was left in
third_party/ upstream project notices and licences
HANDOVER.md  what the next person needs to know
```

## Licence

MIT for the original code in this repository — see [`LICENSE`](LICENSE).
Upstream projects keep their own licences; see [`third_party/`](third_party) and
[`NOTICE`](NOTICE).
