# Build and atomically publish a new ComputeTorrent Provider update to EC2.
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File 08-provider-node\05-desktop-app-shell\publish_update.ps1 `
#       -SigningKey D:\keys\computetorrent-release.pem -Notes "Fix shard download and auto-update"
param(
    [string]$Ec2Host = "ubuntu@54.252.145.14",
    [string]$KeyPath = "$env:USERPROFILE\.ssh\computetorrent.pem",
    [string]$RemoteRepoDir = "/home/ubuntu/Compute_torrent",
    [string]$Notes = "",
    # The private key made with: python sign_provider_release.py new-key
    [Parameter(Mandatory = $true)][string]$SigningKey,
    [switch]$SkipBuild
)

$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$DistDir = Join-Path $PSScriptRoot 'dist'
$LocalUpdatesDir = Join-Path $RepoRoot 'runtime\provider-updates'
$WebsiteDir = Join-Path $RepoRoot 'Website\ComputeTorrent-Provider-Installer'

if (-not $SkipBuild) {
    $py310 = "$env:LOCALAPPDATA\Programs\Python\Python310"
    if (Test-Path $py310) {
        $env:PATH = "$py310;$py310\Scripts;$env:PATH"
    }
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'build_installer.ps1') -SkipDependencies -Clean
    if ($LASTEXITCODE -ne 0) { throw "Installer build failed." }
}

$exePath = Join-Path $DistDir 'ComputeTorrent_Seeder.exe'
$releasePath = Join-Path $DistDir 'provider-release.json'
if (-not (Test-Path -LiteralPath $exePath) -or -not (Test-Path -LiteralPath $releasePath)) {
    throw "Missing build output in $DistDir"
}

foreach ($f in @('ComputeTorrent_Seeder.exe', 'Install-ComputeTorrent.ps1', 'Uninstall-ComputeTorrent.ps1', 'README.txt', 'provider-release.json')) {
    Copy-Item -Force (Join-Path $DistDir $f) (Join-Path $WebsiteDir $f)
}
$zipDest = Join-Path $RepoRoot 'ComputeTorrent-Provider-Installer.zip'
if (-not (Test-Path -LiteralPath $zipDest -PathType Container)) {
    Copy-Item -Force (Join-Path $DistDir 'ComputeTorrent-Seeder-Installer.zip') $zipDest
}

$rel = Get-Content -LiteralPath $releasePath -Raw | ConvertFrom-Json
$exeItem = Get-Item -LiteralPath $exePath
# Providers install only what this key signed. The script asks for the key's password.
$signedPath = Join-Path $DistDir 'signed-release.json'
& python (Join-Path $PSScriptRoot 'sign_provider_release.py') sign --key $SigningKey --installer $exePath --version $rel.petals_provider_build --output $signedPath
if ($LASTEXITCODE -ne 0) { throw "Signing failed; nothing was published." }
$manifest = [ordered]@{
    version             = $rel.petals_provider_build
    filename            = 'ComputeTorrent_Seeder.exe'
    sha256              = $rel.executable_sha256
    size                = [int64]$exeItem.Length
    built_at            = $rel.built_at_utc
    cpu_runtime_digest  = $rel.cpu_runtime_digest
    cuda_runtime_digest = $rel.cuda_runtime_digest
    signed              = [bool]$rel.signed
    signed_release      = Get-Content -LiteralPath $signedPath -Raw | ConvertFrom-Json
}
if ($Notes.Trim()) {
    $manifest['notes'] = $Notes.Trim()
}

New-Item -ItemType Directory -Force -Path $LocalUpdatesDir | Out-Null
$manifestPath = Join-Path $LocalUpdatesDir 'manifest.json'
$manifest | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 -LiteralPath $manifestPath
Copy-Item -Force -LiteralPath $exePath -Destination (Join-Path $LocalUpdatesDir 'ComputeTorrent_Seeder.exe')

if (-not (Test-Path -LiteralPath $KeyPath)) {
    Write-Output "Local build & manifest ready at $LocalUpdatesDir (skipped EC2 upload; key not found at $KeyPath)."
    exit 0
}

Write-Output "Uploading v$($manifest.version) ($([math]::Round($manifest.size / 1MB, 2)) MB) to $Ec2Host ..."
# Upload binary first as .new, then swap binary and manifest atomically so clients never read a partial file
& scp -i $KeyPath $exePath "${Ec2Host}:/tmp/ComputeTorrent_Seeder.exe.new"
if ($LASTEXITCODE -ne 0) { throw "Failed to upload ComputeTorrent_Seeder.exe" }
& scp -i $KeyPath $manifestPath "${Ec2Host}:/tmp/manifest.json.new"
if ($LASTEXITCODE -ne 0) { throw "Failed to upload manifest.json" }

$remoteCmd = "sudo mkdir -p $RemoteRepoDir/runtime/provider-updates && " +
    "sudo chmod 644 /tmp/ComputeTorrent_Seeder.exe.new /tmp/manifest.json.new && " +
    "sudo mv -f /tmp/ComputeTorrent_Seeder.exe.new $RemoteRepoDir/runtime/provider-updates/ComputeTorrent_Seeder.exe && " +
    "sudo mv -f /tmp/manifest.json.new $RemoteRepoDir/runtime/provider-updates/manifest.json && " +
    "curl -fsS http://127.0.0.1:8001/api/provider-update/manifest"
& ssh -i $KeyPath $Ec2Host $remoteCmd
if ($LASTEXITCODE -ne 0) { throw "Remote publish verification failed." }

Write-Output ""
Write-Output "✅ Published v$($manifest.version) to $Ec2Host! Connected providers will detect and update automatically."
