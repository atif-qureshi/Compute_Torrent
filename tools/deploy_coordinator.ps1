# Update the coordinator on its server, check it, and go back when the check fails.
#   deploy_coordinator.ps1 -CheckOnly    look at the running one, change nothing
#   deploy_coordinator.ps1               pull main, rebuild what changed, check
#   deploy_coordinator.ps1 -Rollback     return to the commit before the last deployment
# Deploys what is on origin/main, so push first. The server's .env and data are not touched.
param(
    [Parameter(Mandatory = $true)][string]$Ec2Host,  # such as ubuntu@203.0.113.10
    [string]$KeyPath = "$env:USERPROFILE\.ssh\computetorrent.pem",
    [string]$RemoteRepoDir = '/home/ubuntu/Compute_torrent',
    [int]$MinSeeders = 0,
    [switch]$CheckOnly,
    [switch]$Rollback,
    [switch]$Yes
)
$ErrorActionPreference = 'Stop'
if ($Ec2Host -notmatch '^[\w.-]+@[\w.-]+$') { throw 'Ec2Host must look like ubuntu@203.0.113.10' }
if ($RemoteRepoDir -notmatch '^[\w./~-]+$') { throw 'RemoteRepoDir contains characters that are not allowed' }
if (-not (Test-Path -LiteralPath $KeyPath)) { throw "No SSH key at $KeyPath" }
$action = if ($CheckOnly) { 'check' } elseif ($Rollback) { 'rollback' } else { 'deploy' }
if ($action -ne 'check' -and -not $Yes) {
    Write-Output "This will $action the live coordinator on $Ec2Host. Running answers are interrupted and continue after the restart."
    if ((Read-Host 'Type yes to go on') -ne 'yes') { Write-Output 'Nothing was changed.'; exit 1 }
}
$script = (Get-Content -LiteralPath (Join-Path $PSScriptRoot 'deploy_coordinator.sh') -Raw) -replace "`r", ''
$script | & ssh -i $KeyPath -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 $Ec2Host "tr -d '\r' | bash -s -- $action $RemoteRepoDir $MinSeeders"
if ($LASTEXITCODE -ne 0) { throw "The $action did not succeed. Read the output above." }
