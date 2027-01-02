#!/usr/bin/env bash
# Writes one CSV line per second about this computer until stopped. Usage: ct-monitor.sh [seconds between lines]
# Linux providers and coordinators. GPU columns stay empty without nvidia-smi.
every=${1:-1}
echo time,cpu_pct,ram_used_mib,ram_total_mib,swap_used_mib,net_rx_bytes,net_tx_bytes,gpu_pct,gpu_mem_mib,job_cpu_pct,job_mem
cpu() { awk '/^cpu /{idle=$5+$6; all=0; for(i=2;i<=9;i++) all+=$i; print idle, all}' /proc/stat; }
read -r idle0 all0 < <(cpu)
while sleep "$every"; do
    read -r idle1 all1 < <(cpu)
    load=$(awk -v i=$((idle1 - idle0)) -v a=$((all1 - all0)) 'BEGIN{printf "%.1f", a ? 100 * (1 - i / a) : 0}')
    idle0=$idle1 all0=$all1
    ram=$(awk '/^MemTotal/{t=$2}/^MemAvailable/{a=$2}/^SwapTotal/{s=$2}/^SwapFree/{f=$2}END{printf "%d,%d,%d", (t-a)/1024, t/1024, (s-f)/1024}' /proc/meminfo)
    net=$(awk -F'[: ]+' 'NR>2 && $2!="lo" && $2!~/^(docker|veth|br-)/{r+=$3; t+=$11}END{printf "%d,%d", r, t}' /proc/net/dev)
    gpu=$(nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader,nounits -i 0 2>/dev/null | tr -d ' ')
    job=$(docker ps -q --filter label=computetorrent.role=layer-provider 2>/dev/null | head -1)
    [ -n "$job" ] && job=$(docker stats --no-stream --format '{{.CPUPerc}},{{.MemUsage}}' "$job" 2>/dev/null | sed 's/%//; s# / .*##')
    echo "$(date +%s),$load,$ram,$net,${gpu:-,},${job:-,}"
done
