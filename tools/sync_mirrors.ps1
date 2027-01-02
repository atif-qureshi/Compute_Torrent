# Keeps Website/01-submitter-portal and 08-provider-node/desktop identical. See sync_mirrors.py.
#   sync_mirrors.ps1 -Check          report only
#   sync_mirrors.ps1                 copy every file from the side that was edited
#   sync_mirrors.ps1 -From Website   that side is right where both changed
#   sync_mirrors.ps1 -Verify         then type-check and build the web apps
param([switch]$Check, [string]$From = '', [switch]$Verify)
$ErrorActionPreference = 'Stop'
$arguments = @((Join-Path $PSScriptRoot 'sync_mirrors.py'))
if ($Check) { $arguments += '--check' }
if ($From) { $arguments += @('--from', $From) }
& python @arguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if ($Verify) {
    & (Join-Path $PSScriptRoot 'run_all_checks.ps1') -Only mirrors, web
    exit $LASTEXITCODE
}
