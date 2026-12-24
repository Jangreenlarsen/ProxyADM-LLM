#!/bin/bash
# Henter og bygger llama-server fra en låst commit. Bruges af install.sh og af image/build-iso.sh.
#   build-llama.sh <tom arbejdsmappe> <AVX2> <FMA> <BMI2> <F16C>     (ON/OFF) -> <arbejdsmappe>/out/bin/llama-server
#   build-llama.sh --name <AVX2> <FMA> <BMI2> <F16C>                 -> mappenavnet for den variant
set -euo pipefail
LLAMA_TAG=v1.2.0
LLAMA_COMMIT=7b923e60af99239b876f33c192b736623ab573cf
LLAMA_REPO=https://github.com/ggml-org/llama.cpp

if [ "${1:-}" = --name ]; then echo "$LLAMA_TAG-avx2_$2-fma_$3-bmi2_$4-f16c_$5"; exit 0; fi
W=$1; AVX2=$2; FMA=$3; BMI2=$4; F16C=$5
die() { echo "FEJL: $*" >&2; exit 1; }
git -c advice.detachedHead=false clone -q --depth 1 --branch "$LLAMA_TAG" "$LLAMA_REPO" "$W/src" </dev/null
GOT=$(git -C "$W/src" rev-parse HEAD)
[ "$GOT" = "$LLAMA_COMMIT" ] || die "llama.cpp $LLAMA_TAG har commit $GOT, forventede $LLAMA_COMMIT"
# Ingen web-app, ingen værktøjer (SUBPROCESS) og intet hentet under bygningen
cmake -S "$W/src" -B "$W/out" -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
  -DGGML_NATIVE=OFF -DGGML_SSE42=ON -DGGML_AVX=ON -DGGML_F16C="$F16C" -DGGML_AVX2="$AVX2" -DGGML_FMA="$FMA" -DGGML_BMI2="$BMI2" \
  -DLLAMA_BUILD_IS_DEV=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_APP=OFF -DLLAMA_BUILD_SERVER=ON \
  -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_SUBPROCESS=OFF -DLLAMA_OPENSSL=ON > "$W/cmake.log" 2>&1 </dev/null \
  || { tail -n 30 "$W/cmake.log"; die "cmake fejlede"; }
cmake --build "$W/out" --target llama-server > "$W/build.log" 2>&1 </dev/null || { tail -n 30 "$W/build.log"; die "bygningen fejlede"; }
