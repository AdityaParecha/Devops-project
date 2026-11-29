#!/usr/bin/env bash
# Runs every experiment for the paper, in order, against the real servers.
# Needs: the agent API on 127.0.0.1:8001, the monitoring stack, Ollama, and the 3 EC2 servers.
# Every runner call writes its own tests/results/<timestamp>.json/.csv; this script logs which file is which.
set -u
cd "$(dirname "$0")/.."
PY=/c/Users/adity/.conda/envs/ai-devops-agent/python.exe
LOG=tests/results/experiment_manifest.log
ALL="healthy_control backend_stopped backend_killed database_stopped nginx_stopped nginx_broken_config backend_cpu_hog backend_memory_hog backend_disk_full db_lock_contention backend_db_partition backend_monitoring_down database_slow_network"
ABLATION="backend_stopped database_stopped db_lock_contention backend_disk_full"

run() {  # run <label> <runner args...>
  local label=$1; shift
  echo "=== $(date -Is) START $label: $*" | tee -a "$LOG"
  "$PY" -u tests/run_faults.py "$@" 2>&1 | tee "tests/results/console_${label}.log" | grep -E "Saved|^\[|correct_diagnosis"
  echo "=== $(date -Is) END $label: $(grep Saved tests/results/console_${label}.log | tr '\n' ' ')" | tee -a "$LOG"
}

run E1_tiered_compact --mode tiered --context compact --repeat 3 --load 15 --cases $ALL
run E2_rules_baseline --mode rules  --context compact --repeat 3 --load 15 --cases $ALL
run E3_llm_only       --mode llm    --context compact --repeat 3 --load 15 --cases $ALL
run E4_tiered_raw     --mode tiered --context raw     --repeat 3 --load 15 --cases $ABLATION
echo "=== $(date -Is) START E5_load_trend" | tee -a "$LOG"
"$PY" -u tests/load_trend.py --users 5 15 30 --minutes 3 2>&1 | tee tests/results/console_E5_load_trend.log
echo "=== $(date -Is) END E5_load_trend" | tee -a "$LOG"
ollama stop mistral:latest >/dev/null 2>&1 || true
echo "=== $(date -Is) ALL DONE" | tee -a "$LOG"
