#requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Kit,
    [Parameter(Mandatory)] [ValidatePattern('^[0-9a-f]{64}$')] [string] $ManifestSha256,
    [switch] $WithNvidia,
    [string] $SourceDirectory = "$PSScriptRoot\..\compat\windows\probes\wind"
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $IsWindows -or -not [Environment]::Is64BitProcess) { throw 'Use 64-bit PowerShell on Windows' }

function Get-WindHash([string] $Path) {
    $file = Get-Item -LiteralPath $Path
    if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Expected a regular file'
    }
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

# Use a kit just produced by Build-WindowsWind.ps1. Do not accept downloaded executables.
$base = (Resolve-Path -LiteralPath $Kit).ProviderPath
$source = (Resolve-Path -LiteralPath $SourceDirectory).ProviderPath
if ((Get-WindHash "$base\manifest.json") -ne $ManifestSha256) { throw 'Unexpected build manifest' }
$manifest = Get-Content -Raw -LiteralPath "$base\manifest.json" | ConvertFrom-Json -AsHashtable
if ($manifest.suite -cne 'neko-wind-1' -or $manifest.schema -ne 1) { throw 'Unexpected kit' }
foreach ($name in 'scene.hpp','device.hpp','nine.hpp','eleven.hpp','twelve.hpp','wind.hlsl','wind.cpp') {
    if ((Get-WindHash "$source\$name") -cne $manifest.sources[$name]) { throw "Changed $name" }
}
foreach ($arch in 'x86','x64') {
    $files = @(Get-ChildItem -LiteralPath "$base\$arch\kit" -Force)
    if ($files.Count -ne 3) { throw "Unexpected kit content for $arch" }
    foreach ($api in 9,11,12) {
        $name = "Wind$api.exe"
        if ((Get-WindHash "$base\$arch\kit\$name") -cne $manifest.binaries[$arch][$name]) {
            throw "Changed $arch/$name"
        }
    }
}

$report = [ordered]@{
    schema = 1
    suite = 'neko-wind-windows-1'
    manifest = $ManifestSha256.ToLowerInvariant()
    windows = [Environment]::OSVersion.Version.ToString()
    devices = @()
    samples = [ordered]@{}
}
foreach ($gpu in Get-CimInstance -ClassName Win32_VideoController) {
    if ($gpu.PNPDeviceID -match '^PCI\\VEN_([0-9A-F]{4})&DEV_([0-9A-F]{4})') {
        $report.devices += [ordered]@{
            name = $gpu.Name
            vendor = [Convert]::ToInt32($Matches[1], 16)
            device = [Convert]::ToInt32($Matches[2], 16)
            driver = $gpu.DriverVersion
        }
    }
}
$root = "$base\reference"
if (Test-Path -LiteralPath $root) { throw 'Reference already exists. Use a fresh kit.' }
[void] (New-Item -ItemType Directory -Path $root)
foreach ($arch in 'x86','x64') {
    foreach ($api in 9,11,12) {
        $name = "Wind$api.exe"
        $path = "$base\$arch\kit\$name"
        $targets = if ($api -eq 9) { 'reference' } else { 'reference','reference-warp' }
        if ($WithNvidia -and $api -ne 9) { $targets += 'reference-nvidia' }
        foreach ($mode in $targets) {
            $key = "$arch-$api-$mode"
            $dest = "$root\$key"
            [void] (New-Item -ItemType Directory -Path $dest)
            $report.samples[$key] = @()
            foreach ($pass in 1,2) {
                if ((Get-WindHash $path) -cne $manifest.binaries[$arch][$name]) { throw 'Program changed' }
                if (@(Get-ChildItem -LiteralPath "$base\$arch\kit" -Force).Count -ne 3) { throw 'Unexpected library' }
                $info = [Diagnostics.ProcessStartInfo]::new()
                $info.FileName = $path
                $info.WorkingDirectory = $dest
                $info.UseShellExecute = $false
                $info.CreateNoWindow = $true
                $info.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden
                $info.ArgumentList.Add("--$mode")
                $info.Environment['TEMP'] = $info.Environment['TMP'] = $dest
                $watch = [Diagnostics.Stopwatch]::StartNew()
                $proc = [Diagnostics.Process]::Start($info)
                try {
                    if (-not $proc.WaitForExit(90000)) {
                        $proc.Kill()
                        $proc.WaitForExit()
                        throw "Reference timed out at $key / $pass"
                    }
                    $watch.Stop()
                    if ($proc.ExitCode -ne 0) {
                        $detail = if (Test-Path -LiteralPath "$dest\wind-error.txt") {
                            Get-Content -Raw -LiteralPath "$dest\wind-error.txt"
                        } else { "exit $($proc.ExitCode)" }
                        throw "Reference failed at $key / $pass. $detail"
                    }
                } finally {
                    $proc.Dispose()
                }
                $log = "$dest\wind-$pass.jsonl"
                $rows = @(Get-Content -LiteralPath $log | ForEach-Object { $_ | ConvertFrom-Json })
                if ($rows[0].kind -cne 'startup' -or $rows[-1].kind -cne 'done' -or
                    $rows[0].api -ne $api -or $rows[0].load -ne ($pass - 1)) { throw "Incomplete $key" }
                $record = [ordered]@{
                    time_ms = $watch.ElapsedMilliseconds
                    log = Get-WindHash $log
                    save = Get-WindHash "$dest\wind-flight.dat"
                    exe = Get-WindHash $path
                }
                $report.samples[$key] += $record
                Write-Output "NEKO_WIND $key $pass $($rows[0].name) $($rows[0].first_us)"
            }
        }
    }
}
if ((Get-WindHash "$base\manifest.json") -ne $ManifestSha256) { throw 'Build manifest changed' }
$report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath "$root\windows.json" -Encoding utf8NoBOM
Write-Output "NEKO_WIND_REFERENCE $($report.samples.Count)"
