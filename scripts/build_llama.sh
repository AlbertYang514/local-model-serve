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

cd "$SRC"
export CUDACXX="$CUDA_HOME/bin/nvcc"
export PATH="$CUDA_HOME/bin:$PATH"

cmake -B build -DCMAKE_BUILD_TYPE=Release \
  -DGGML_CUDA=ON \
  -DCMAKE_CUDA_ARCHITECTURES="$ARCH" \
  -DGGML_NATIVE=ON \
  -DLLAMA_CURL=OFF \
  -DLLAMA_OPENSSL=OFF \
  -DGGML_CCACHE=OFF

cmake --build build -j "$(nproc)" --target llama-server llama-cli llama-bench
echo "built: $SRC/build/bin/"
