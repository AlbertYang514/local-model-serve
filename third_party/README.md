# Third-party components

Nothing here is vendored source. This directory records what the deployment
depends on, at which version, and under which licence, so a future rebuild is
reproducible and licensing stays clear.

## llama.cpp

* Upstream: https://github.com/ggml-org/llama.cpp
* Licence: MIT
* Version used: built from the upstream master tarball on 2026-12-07; the binary
  reports `version: 1.1.1-dev (build 0, commit unknown)`.
* Obtained via `https://api.github.com/repos/ggml-org/llama.cpp/tarball/master`
  (the git protocol clone and the `codeload` tarball were unreliable from the
  deployment network).
* Build: `-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=120 -DGGML_NATIVE=ON`,
  CUDA 13.0, GCC 13.3.
* **Reproducibility gap:** no commit id is embedded. For a pinned rebuild, clone
  and check out a tag, and record the commit in this file.

## Model weights

| Repo | Revision | Licence |
|---|---|---|
| `Qwen/Qwen4-35B-A3B` | upstream BF16 reference | Apache-2.0 |
| `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF` | downloaded 2026-12-07 | Apache-2.0 (see model card for the GSQ/RCO method papers) |

The weights are **not** part of this repository. They are ~96 GB in total
(14.5 GB main split + 41 GB n-gram table + 0.9 GB vision projector).

## Python packages used by the benchmark scripts

| Package | Version tested | Licence |
|---|---|---|
| `openai` | current release at the time | Apache-2.0 |
| `gguf` | only needed by the older verification snippets | MIT |

The shipped `scripts/verify-gguf.py` is a standalone implementation with no
dependencies.

## System packages

* nginx (distro package) — configuration templates only
* `openssl` — key generation
* `nvidia-smi` (driver 595.112.07) — probing and isolation checks
