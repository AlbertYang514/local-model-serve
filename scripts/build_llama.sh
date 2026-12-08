#!/bin/bash
# build_llama.sh — build llama.cpp with CUDA for Blackwell (sm_120).
#
# Verified on: Ubuntu 24.04, CUDA toolkit 13.0, GCC 13.3, RTX 5060 Ti (compute 12.0).
# Produces: $SRC/build/bin/{llama-server,llama-cli,llama-bench}
#
# Source acquisition note: GitHub tarball downloads via the git protocol were
# unreliable from some networks; the API tarball endpoint worked:
#   curl -sL -o src.tgz https://api.github.com/repos/ggml-org/llama.cpp/tarball/master
# Record the resulting tree hash yourself if you need a pinned reference.
set -euo pipefail
SRC="${1:-/opt/model-serve/llama.cpp}"
CUDA_HOME="${CUDA_HOME:-/usr/local/cuda}"
ARCH="${CMAKE_CUDA_ARCHITECTURES:-120}"   # 120 = Blackwell (RTX 50xx, RTX PRO, B-series)
# The 1M profile uses q4_0 K/V; the 128K profile uses q8_0 K / q4_0 V.
# Upstream only compiles same-type combinations by default, so include both
# mixed kernels explicitly. Semicolons are part of the CMake value.
FA_QUANTS="${FA_QUANTS:-q4_0-q4_0;q8_0-q8_0;q8_0-q4_0;f16-f16;bf16-bf16;f8_e4m3-f8_e4m3}"

cd "$SRC"
export CUDACXX="$CUDA_HOME/bin/nvcc"
export PATH="$CUDA_HOME/bin:$PATH"

cmake -B build -DCMAKE_BUILD_TYPE=Release \
  -DGGML_CUDA=ON \
  -DGGML_CUDA_FA=ON \
  -DGGML_CUDA_FA_QUANTS="$FA_QUANTS" \
  -DCMAKE_CUDA_ARCHITECTURES="$ARCH" \
  -DGGML_NATIVE=ON \
  -DLLAMA_CURL=OFF \
  -DLLAMA_OPENSSL=OFF \
  -DGGML_CCACHE=OFF

cmake --build build -j "$(nproc)" --target llama-server llama-cli llama-bench
echo "built: $SRC/build/bin/"
