# Build, sign and publish one provider release:
#   release_provider.ps1 -Version 2027.1.2-fix1 -SigningKey D:\keys\computetorrent-release.pem -Ec2Host ubuntu@203.0.113.10
#   release_provider.ps1 -Version 2027.1.2-fix1 -SigningKey D:\keys\... -BuildOnly    signs it, uploads nothing
# Asks for the signing key's password. Installed apps update by themselves after publishing.
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^\d{4}\.\d{1,2}\.\d{1,2}-[a-z0-9]+$')][string]$Version,
    [Parameter(Mandatory = $true)][string]$SigningKey,
    [string]$Ec2Host = '',
    [string]$KeyPath = "$env:USERPROFILE\.ssh\computetorrent.pem",
    [string]$RemoteRepoDir = '/home/ubuntu/Compute_torrent',
    [string]$Notes = '',
    [switch]$BuildOnly,
    [switch]$SkipTests,
    [switch]$Yes
)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Shell = Join-Path $Root '08-provider-node\05-desktop-app-shell'
Set-Location $Root
if (-not $BuildOnly -and -not $Ec2Host) { throw 'Give -Ec2Host, or -BuildOnly to publish nothing.' }
if (-not (Test-Path -LiteralPath $SigningKey)) { throw "No signing key at $SigningKey. Create it once with: python 08-provider-node\05-desktop-app-shell\sign_provider_release.py new-key --key $SigningKey" }
if ((Get-Content -LiteralPath (Join-Path $Shell 'release_key.py') -Raw) -notmatch 'RELEASE_PUBLIC_KEY = "[0-9a-f]{64}"') {
    throw 'release_key.py has no public key, so this build could never update itself. Create the signing key first and commit release_key.py.'
}

# Versions compare by their date, so an older one would be ignored by every installed app.
$utf8 = New-Object System.Text.UTF8Encoding $false
foreach ($folder in @('08-provider-node', 'desktop')) {
    $file = Join-Path $Root "$folder\05-desktop-app-shell\petals_control.py"
    $text = [IO.File]::ReadAllText($file)
    $current = [regex]::Match($text, 'PROVIDER_BUILD = "([^"]+)"').Groups[1].Value
    if (([version]($Version -split '-')[0]) -lt ([version]($current -split '-')[0])) { throw "$Version is older than the current $current" }
    [IO.File]::WriteAllText($file, ($text -replace 'PROVIDER_BUILD = "[^"]+"', "PROVIDER_BUILD = `"$Version`""), $utf8)
}
& python tools\sync_mirrors.py --check
if ($LASTEXITCODE -ne 0) { throw 'The desktop copy differs. Run tools\sync_mirrors.ps1 first.' }
if (-not $SkipTests) {
    & (Join-Path $PSScriptRoot 'run_all_checks.ps1') -Only secrets, syntax, tests
    if ($LASTEXITCODE -ne 0) { throw 'Checks failed; nothing was built.' }
}
Push-Location (Join-Path $Root '08-provider-node\04-webtorrent-sync')
try { & npm ci --omit=dev --no-audit --no-fund; if ($LASTEXITCODE -ne 0) { throw 'npm ci failed' } } finally { Pop-Location }

if ($BuildOnly) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Shell 'build_installer.ps1') -SkipDependencies -Clean
    if ($LASTEXITCODE -ne 0) { throw 'The build failed.' }
    $dist = Join-Path $Shell 'dist'
    & python (Join-Path $Shell 'sign_provider_release.py') sign --key $SigningKey --installer (Join-Path $dist 'ComputeTorrent_Seeder.exe') --version $Version --output (Join-Path $dist 'signed-release.json')
    if ($LASTEXITCODE -ne 0) { throw 'Signing failed.' }
    Write-Output "Built and signed $Version in $dist. Nothing was uploaded."
    exit 0
}
if (-not $Yes) {
    Write-Output "This builds $Version and publishes it on $Ec2Host. Every connected provider installs it."
    if ((Read-Host 'Type yes to go on') -ne 'yes') { Write-Output 'Nothing was published.'; exit 1 }
}
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Shell 'publish_update.ps1') -SigningKey $SigningKey -Ec2Host $Ec2Host -KeyPath $KeyPath -RemoteRepoDir $RemoteRepoDir -Notes $Notes
if ($LASTEXITCODE -ne 0) { throw 'Publishing failed.' }

$hostName = ($Ec2Host -split '@')[-1]
$manifest = Invoke-RestMethod -Uri "http://${hostName}:8001/api/provider-update/manifest" -TimeoutSec 30
$local = (Get-FileHash -LiteralPath (Join-Path $Shell 'dist\ComputeTorrent_Seeder.exe') -Algorithm SHA256).Hash.ToLowerInvariant()
if ($manifest.version -ne $Version -or $manifest.sha256 -ne $local -or -not $manifest.signed_release.signature) {
    throw "The server offers $($manifest.version) ($($manifest.sha256)), not this build."
}
Write-Output "Published $Version. The server's manifest matches this build and is signed."
Write-Output 'Commit the new PROVIDER_BUILD in both petals_control.py files.'
