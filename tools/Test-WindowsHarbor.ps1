#requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Kit,
    [Parameter(Mandatory)] [ValidatePattern('^[0-9a-f]{64}$')] [string] $ManifestSha256,
    [Parameter(Mandatory)] [string] $Movie,
    [string] $SourceDirectory = "$PSScriptRoot\..\compat\windows\probes\harbor"
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $IsWindows -or -not [Environment]::Is64BitProcess) { throw 'Use 64-bit PowerShell on Windows' }

function Get-HarborHash([string] $Path) {
    $file = Get-Item -LiteralPath $Path
    if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Expected a regular file'
    }
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

# Use a kit just produced by Build-WindowsHarbor.ps1. Do not accept downloaded executables.
$base = (Resolve-Path -LiteralPath $Kit).ProviderPath
$source = (Resolve-Path -LiteralPath $SourceDirectory).ProviderPath
if ((Get-HarborHash "$base\manifest.json") -ne $ManifestSha256) { throw 'Unexpected build manifest' }
$manifest = Get-Content -Raw -LiteralPath "$base\manifest.json" | ConvertFrom-Json -AsHashtable
if ($manifest.suite -cne 'neko-harbor-1' -or $manifest.schema -ne 1) { throw 'Unexpected kit' }
foreach ($name in 'source.hpp','player.hpp','harbor.cpp') {
    if ((Get-HarborHash "$source\$name") -cne $manifest.sources[$name]) { throw "Changed $name" }
}
foreach ($arch in 'x86','x64') {
    $files = @(Get-ChildItem -LiteralPath "$base\$arch\kit" -Force)
    if ($files.Count -ne 2) { throw "Unexpected kit content for $arch" }
    foreach ($name in 'Harbor.exe','Beacon.exe') {
        if ((Get-HarborHash "$base\$arch\kit\$name") -cne $manifest.binaries[$arch][$name]) {
            throw "Changed $arch/$name"
        }
    }
}

$report = [ordered]@{
    schema = 1
    suite = 'neko-harbor-windows-1'
    manifest = $ManifestSha256.ToLowerInvariant()
    windows = [Environment]::OSVersion.Version.ToString()
    clip = 'ae8a60cd624479fdfab516c234398650e39eb24e65b575e83b2f2154f83e1a45'
    samples = [ordered]@{}
}
if ((Get-HarborHash $Movie) -cne $report.clip) { throw 'Use the exact original Lighthouse clip' }
$root = "$base\reference"
if (Test-Path -LiteralPath $root) { throw 'Reference already exists. Use a fresh kit.' }
[void] (New-Item -ItemType Directory -Path $root)
foreach ($arch in 'x86','x64') {
    foreach ($title in 'Harbor','Beacon') {
        $key = "$arch-$title"
        $path = "$base\$arch\kit\$title.exe"
        $dest = "$root\$key"
        [void] (New-Item -ItemType Directory -Path $dest)
        $clip = "$dest\Lighthouse.mp4"
        Copy-Item -LiteralPath $Movie -Destination $clip
        if ((Get-HarborHash $clip) -cne $report.clip) { throw 'Changed movie' }
        if ((Get-HarborHash $path) -cne $manifest.binaries[$arch]["$title.exe"]) { throw 'Changed executable' }
        if (@(Get-ChildItem -LiteralPath "$base\$arch\kit" -Force).Count -ne 2) { throw 'Unexpected library' }
        $info = [Diagnostics.ProcessStartInfo]::new()
        $info.FileName = $path
        $info.WorkingDirectory = $dest
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        $info.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden
        $info.ArgumentList.Add('--reference')
        $info.Environment['TEMP'] = $info.Environment['TMP'] = $dest
        $watch = [Diagnostics.Stopwatch]::StartNew()
        $proc = [Diagnostics.Process]::Start($info)
        $log = "$dest\harbor.jsonl"
        try {
            if (-not $proc.WaitForExit(90000)) {
                $proc.Kill()
                $proc.WaitForExit()
                throw "Reference timed out at $key"
            }
            $watch.Stop()
            if ($proc.ExitCode -ne 0) {
                $note = if (Test-Path -LiteralPath $log) {
                    $last = Get-Content -LiteralPath $log -Tail 1
                    $last.Substring(0, [Math]::Min(192, $last.Length))
                } else { "exit $($proc.ExitCode)" }
                throw "Reference failed at $key. $note"
            }
        } finally {
            $proc.Dispose()
        }
        if ((Get-HarborHash $clip) -cne $report.clip) { throw 'Movie changed during playback' }
        $record = [ordered]@{
            time_ms = $watch.ElapsedMilliseconds
            log = Get-HarborHash $log
            save = Get-HarborHash "$dest\pier.sav"
            exe = Get-HarborHash $path
        }
        $report.samples[$key] = $record
        Write-Output "NEKO_HARBOR $key $($record.time_ms)"
    }
}
if ((Get-HarborHash "$base\manifest.json") -ne $ManifestSha256) { throw 'Build manifest changed' }
$report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath "$root\windows.json" -Encoding utf8NoBOM
Write-Output "NEKO_HARBOR_REFERENCE $($report.samples.Count)"
