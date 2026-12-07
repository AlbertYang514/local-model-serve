# Third-party components

Nothing here is vendored source. This directory records what the deployment
depends on, at which version, and under which licence, so a future rebuild is
reproducible and licensing stays clear.

## llama.cpp

* Upstream: https://github.com/ggml-org/llama.cpp
* Licence: MIT
* **Upstream commit: `aace1f59402c58ada651eb08b736b2edaac597d0`**
  (2026-12-07, "vulkan : fix ROUND ...", the tip of master when the tarball was
  downloaded). This closes the earlier "commit unknown" gap.
* How it was identified: the deployed source tree was downloaded as a tarball
  with no `.git`. Three independent files hash-match the upstream raw files at
  that commit:

  | File | SHA-256 of local file and upstream raw file |
  |---|---|
  | `common/speculative.cpp` | `2aa4b3b954c9658b276a3e4476b167fc8643bfb49e45e36b251cf333ed681e8e` |
  | `src/llama-context.cpp` | `f7e12c44b741b4e531a8ac190c288630cf37263287ad95359a8081e28ea715a6` |
  | `CMakeLists.txt` | `aae3b95b577e752b3c870d912af86af7e7db90d00c318fafd1ae7397dd82fdd1` |

* Tarball: `https://api.github.com/repos/ggml-org/llama.cpp/tarball/master`,
  downloaded 2026-12-07 21:20 +08:00,
  SHA-256 `fb4babf0a9369d2bf2951758bd55ea2cd25438e3e2e95ba89377b2fcf8da5c05`.
* Build: `-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=120 -DGGML_NATIVE=ON
  -DLLAMA_CURL=ON -DLLAMA_OPENSSL=OFF`, CUDA 13.0, GCC 13.3.0.
* Binary reports `version: 1.1.1-dev (build 0, commit unknown)` because a tarball
  build does not embed the SHA; the commit above is the verified source commit.
* Deployed binary hashes (production build directory, not part of this repo):

  | File | SHA-256 |
  |---|---|
  | `llama-server` | `2a1cb94d9be7f08d91d87f0d2b61c1bee04c29c84546c3117c9984aaa483f57f` |
  | `libllama.so` | `f8435604e99782b9d7f634fa214f6d76e5ff7f241656bf9e5bbddd3a05f6af3b` |
  | `libggml-cuda.so.1.2.0` | `b3bcae3c460380da435680059ab570c82dc4f44cee2508494278683d4ea02167` |
  | `libggml-base.so.1.2.0` | `f6933e3a2c23bf6ff243ef4d19f8025376b036b85232190b9baa2ff9f92857a2` |

* Rebuild with a pinned checkout:

  ```bash
  git clone https://github.com/ggml-org/llama.cpp
  git -C llama.cpp checkout aace1f59402c58ada651eb08b736b2edaac597d0
  cmake -B llama.cpp/build -DCMAKE_BUILD_TYPE=Release \
    -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=120 -DGGML_NATIVE=ON \
    -DLLAMA_CURL=ON -DLLAMA_OPENSSL=OFF
  cmake --build llama.cpp/build -j 12
  ```

* The default FA vector kernels are `q4_0-q4_0`, `q8_0-q8_0`, `f16-f16`,
  `bf16-bf16`, `f8_e4m3-f8_e4m3`. An experimental build outside production adds
  `q8_0-q4_0` so a mixed main KV cache does not fall back to F16 conversion.

## Qwen4 chat template

* Source: the `tokenizer.chat_template` embedded in the Qwen4 GGUF (Apache-2.0).
* File: `config/chat-template-qwen4.jinja`.
* Modification: one block, so an explicit `reasoning_effort=off` disables thinking
  instead of raising `Conflicting thinking settings`. No other template logic was
  changed. SHA-256 of the shipped file:
  `38b57388ac2e2d18f6ed38d5366e7cc8210d1d8376e390404ea5eddd675a34f7`.
* Used by production via `--chat-template-file`.

## Model weights

| Repo | Revision | Licence |
|---|---|---|
| `Qwen/Qwen4-35B-A3B` | upstream BF16 reference | Apache-2.0 |
| `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF` | downloaded 2026-12-07 | Apache-2.0 (see model card for the GSQ/RCO method papers) |

The weights are **not** part of this repository. They are ~96 GB in total
(14.5 GB main split + 41 GB n-gram table + 0.9 GB vision projector).

Verified locally:

| File | SHA-256 |
|---|---|
| `Qwen4-35B-A3B-GSQ-RCO-Q2_K_XL-00001-of-00002.gguf` | `a9664f034322c58aa2f2ccc39e7dc98e4b794ffcb835493eff1580a82b45071d` |
| `Qwen4-35B-A3B-ngram-BF16.gguf` (39,063 MiB) | split 2 symlink target; verify with `scripts/verify-gguf.py` |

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
* OpenCode v2.4.5 — client compatibility test only, not a runtime dependency
