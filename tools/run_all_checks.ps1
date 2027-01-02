# Everything that must pass before a push. Arguments go to run_all_checks.py, for example:
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_all_checks.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_all_checks.ps1 -Skip web
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_all_checks.ps1 -InstallHook
param(
    [string[]]$Only = @(),
    [string[]]$Skip = @(),
    # The Python with the test packages. Default: .venv in the repository, else python.
    [string]$Python = '',
    # Runs the fast checks before every git push. Undo: delete .git\hooks\pre-push
    [switch]$InstallHook
)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if ($InstallHook) {
    $hook = Join-Path $Root '.git\hooks\pre-push'
    if (Test-Path -LiteralPath $hook) { throw "$hook exists already. Look at it and delete it first." }
    $text = "#!/bin/sh`nexec powershell.exe -NoProfile -ExecutionPolicy Bypass -File tools/run_all_checks.ps1 -Skip web,audit`n"
    [IO.File]::WriteAllText($hook, $text)
    Write-Output "Installed $hook"
    exit 0
}
if (-not $Python) {
    $venv = Join-Path $Root '.venv\Scripts\python.exe'
    $Python = if (Test-Path -LiteralPath $venv) { $venv } else { 'python' }
}
$arguments = @((Join-Path $PSScriptRoot 'run_all_checks.py'))
# -File passes "a,b" as one text.
$Only = @($Only | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
$Skip = @($Skip | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
if ($Only.Count) { $arguments += '--only'; $arguments += $Only }
if ($Skip.Count) { $arguments += '--skip'; $arguments += $Skip }
& $Python @arguments
exit $LASTEXITCODE
