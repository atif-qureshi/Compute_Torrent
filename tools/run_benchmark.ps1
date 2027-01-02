# One benchmark in one dated folder: 1 warm-up run, then 5 repeats of each planner.
#   run_benchmark.ps1 -Track A                          CPU providers
#   run_benchmark.ps1 -Track B -Url http://host:8001    GPU providers
#   run_benchmark.ps1 -Track A -PingHosts 10.0.0.5 -Iperf3Hosts 10.0.0.5    also measures the links
# Needs a running coordinator with providers, and its API token in .env or COMPUTETORRENT_API_TOKEN.
# For provider CPU, RAM and GPU over time, run tools/ct-monitor.sh there and add the CSVs to the folder.
param(
    [Parameter(Mandatory = $true)][ValidateSet('A', 'B')][string]$Track,
    [string]$Url = 'http://127.0.0.1:8001',
    [string]$Model = 'bigscience/bloomz-560m',
    [int]$Repeats = 5,
    [int]$Tokens = 64,
    [string]$Network = 'not limited',
    [string[]]$PingHosts = @(),
    [string[]]$Iperf3Hosts = @(),
    [string]$Output = ''
)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$device = if ($Track -eq 'A') { 'cpu' } else { 'cuda' }
if (-not $Output) { $Output = Join-Path $Root ("runtime\benchmarks\{0}-track-{1}" -f (Get-Date -Format 'yyyyMMdd-HHmmss'), $Track) }
New-Item -ItemType Directory -Force -Path $Output | Out-Null
foreach ($name in $PingHosts) { & ping -n 20 $name | Out-File -Encoding utf8 (Join-Path $Output "ping-$($name -replace '[^\w.-]', '_').txt") }
foreach ($name in $Iperf3Hosts) {
    if (-not (Get-Command iperf3 -ErrorAction SilentlyContinue)) { throw 'iperf3 is not installed on this computer.' }
    & iperf3 -c $name -t 10 -J | Out-File -Encoding utf8 (Join-Path $Output "iperf3-$($name -replace '[^\w.-]', '_').json")
}
Set-Location $Root
$raw = Join-Path $Output 'runs.jsonl'
& python 11-evaluation-benchmark\run_live_experiments.py planners --url $Url --model-id $Model --repeats $Repeats --tokens $Tokens --network $Network --output $raw |
    Tee-Object -FilePath (Join-Path $Output 'summary.txt')
$result = $LASTEXITCODE
if (Test-Path -LiteralPath $raw) {
    & python tools\collect_benchmark.py $raw $Output --device $device --repeats $Repeats
    if ($LASTEXITCODE -ne 0) { $result = 1 }
}
Write-Output "Results: $Output"
exit $result
