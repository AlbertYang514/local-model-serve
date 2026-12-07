#!/bin/bash
# powtest.sh — power/energy sampling kept from the deployment run.
# Note: changing the GPU power limit needs root, and this card's minimum
# equals its default (150 W), so the sweep points below do not apply. Kept as
# a record of the method.
# Power/energy sweep for the 5060 Ti only. Restores original limit at the end and on error.
# usage: powtest.sh <PL_W> <TAG>
set -u
PL=$1; TAG=$2
UUID="${GPU_UUID:?set GPU_UUID (full GPU UUID, not an index)}"
ORIG_PL=$(nvidia-smi -i $UUID --query-gpu=power.limit --format=csv,noheader,nounits | tr -d ' ')
ORIG_PL=${ORIG_PL%.*}
OUT=/data/qwen4-deploy/bench/power-$TAG.csv
restore() { nvidia-smi -i $UUID -pl "$ORIG_PL" >/dev/null 2>&1; echo "restored PL=$ORIG_PL tag=$TAG" >> /data/qwen4-deploy/logs/power.log; }
trap restore EXIT INT TERM
echo "pl_w,phase,t_s,gpu_w,mem_used_mib,util" > $OUT
nvidia-smi -i $UUID -pl "$PL" >/dev/null 2>&1 || { echo "pl set failed" >> /data/qwen4-deploy/logs/power.log; exit 1; }
ACT=$(nvidia-smi -i $UUID --query-gpu=power.limit --format=csv,noheader,nounits)
T0=$(date +%s.%N)
for i in 1 2 3 4 5; do
  nvidia-smi -i $UUID --query-gpu=power.draw,memory.used,utilization.gpu --format=csv,noheader,nounits | \
    awk -v t=$(echo "$(date +%s.%N) - $T0" | bc) -v pl=$ACT '{print pl",idle,"t","$1","$2","$3}' >> $OUT
  sleep 1
done
cd /data/qwen4-deploy/bench
for run in 1 2; do
  S=$(date +%s.%N)
  ( ../venv/bin/python tpbench.py --key testkey123 --tag "pow-$TAG-$run" --effort low --max-tokens 768 --repeat 1 --only zh_qa > /data/qwen4-deploy/logs/pow-$TAG-$run.log 2>&1 ) &
  BG=$!
  while kill -0 $BG 2>/dev/null; do
    nvidia-smi -i $UUID --query-gpu=power.draw,memory.used,utilization.gpu --format=csv,noheader,nounits | \
      awk -v t=$(echo "$(date +%s.%N) - $T0" | bc) -v pl=$ACT '{print pl",load,"t","$1","$2","$3}' >> $OUT
    sleep 0.5
  done
  E=$(date +%s.%N)
  echo "run $run: $(grep decode_med /data/qwen4-deploy/logs/pow-$TAG-$run.log) elapsed=$(echo "$E - $S" | bc)" >> /data/qwen4-deploy/logs/power.log
done
