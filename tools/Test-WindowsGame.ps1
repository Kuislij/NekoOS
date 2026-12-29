#requires -Version 7.3
# Only run in a fresh directory made by Build-WindowsProbes.ps1 -Games.
[CmdletBinding()]
param([Parameter(Mandatory)] [string] $Kit)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $IsWindows) { throw 'This reference test requires Windows' }
$base = (Resolve-Path -LiteralPath $Kit).ProviderPath
$manifest = Get-Content -Raw -Encoding utf8 -LiteralPath "$base\manifest.json" | ConvertFrom-Json -AsHashtable
if ($manifest.suite -cne 'neko-lantern-1' -or $manifest.schema -ne 1) { throw 'Unknown fixture version' }
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$report = [ordered]@{
    schema = 1
    environment = 'windows-host'
    build = [Environment]::OSVersion.Version.ToString()
    architecture = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
    display = 'hidden Win32 events and GDI memory surface'
    fixture = $manifest
    samples = [ordered]@{}
}
function Get-LanternDigest([string] $File) {
    return (Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Confirm-LanternImage([string] $Path, [string] $Name) {
    if ((Get-LanternDigest $Path) -cne $manifest.binaries[$arch][$Name]) { throw "Image changed: $Name" }
}
function Invoke-LanternCase([string] $Name, [string] $Directory, [string] $Binary,
                            [string] $Argument, [int] $Expected, [string] $Position = '') {
    $exe = "$Directory\$Binary"
    Confirm-LanternImage $exe $Binary
    $info = [Diagnostics.ProcessStartInfo]::new($exe)
    $info.WorkingDirectory = $Directory
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden
    $info.ArgumentList.Add($Argument)
    $job = [Diagnostics.Process]::Start($info)
    try {
        if (-not $job.WaitForExit(30000)) {
            $job.Kill($true)
            throw "Timed out in $Name"
        }
        if ($job.ExitCode -ne $Expected) { throw "$arch/$Name expected $Expected, got $($job.ExitCode)" }
        $sample = [ordered]@{ exit = $job.ExitCode; argument = $Argument }
        if ($Position) {
            $save = "$Directory\Save\slot.txt"
            if ([IO.File]::ReadAllText($save, $utf8) -cne "Lantern 1.0`n$season`n$Position`n") {
                throw "Incorrect save in $Name"
            }
            $sample['save_sha256'] = Get-LanternDigest $save
        }
        $cases[$Name] = $sample
        Write-Host "$arch/$Name OK"
    } finally { $job.Dispose() }
}

if (Test-Path -LiteralPath "$base\reference.json") { throw 'Use a new fixture build' }
foreach ($arch in 'x86','x64') {
    $folder = "$base\reference-$arch"
    if (Test-Path -LiteralPath $folder) { throw "Use a fresh build directory ($folder already exists)" }
    $season = if ($arch -eq 'x86') { 'Весна' } else { 'Зима' }
    $cases = [ordered]@{}
    $source = "$folder\Мастер  установки"
    $game = "$source\Install"
    $portable = "$folder\Папка  игры"
    foreach ($path in "$source\Payload",$game,"$portable\Data") { [void][IO.Directory]::CreateDirectory($path) }
    foreach ($name in 'Game.exe','Setup.exe') { Confirm-LanternImage "$base\$arch\kit\$name" $name }
    [IO.File]::Copy("$base\$arch\kit\Setup.exe","$source\Setup.exe")
    [IO.File]::Copy("$base\$arch\kit\Game.exe","$source\Payload\Game.exe")
    [IO.File]::Copy("$base\$arch\kit\Game.exe","$portable\Game.exe")
    foreach ($path in $portable,$source) { [IO.File]::WriteAllText("$path\.neko-test-root", 'NekoOS QA 1', $utf8) }
    [IO.File]::WriteAllText("$portable\Data\Карта  01.txt", $season, $utf8)
    Invoke-LanternCase 'portable-first' $portable 'Game.exe' '--first' 0 '1 2'
    Invoke-LanternCase 'portable-second' $portable 'Game.exe' '--second' 0 '2 3'
    Invoke-LanternCase 'portable-reopen' $portable 'Game.exe' '--verify' 0 '2 3'
    Invoke-LanternCase 'missing-part' $source 'Setup.exe' '--install' 2
    [IO.File]::WriteAllText("$source\Payload\Часть  1.dat", $season, $utf8)
    Invoke-LanternCase 'cancel' $source 'Setup.exe' '--cancel' 1223
    if ([IO.Directory]::GetFileSystemEntries($game).Length) { throw 'Cancelled installation wrote a file' }
    Invoke-LanternCase 'install' $source 'Setup.exe' '--install' 0
    if ([IO.File]::ReadAllText("$game\Data\Build.txt", $utf8) -cne 'Lantern 1.0 | worker') { throw 'No worker result' }
    Confirm-LanternImage "$game\Game.exe" 'Game.exe'
    Invoke-LanternCase 'installed-first' $game 'Game.exe' '--first' 0 '1 2'
    Invoke-LanternCase 'installed-second' $game 'Game.exe' '--second' 0 '2 3'
    Invoke-LanternCase 'installed-reopen' $game 'Game.exe' '--verify' 0 '2 3'
    $report.samples[$arch] = $cases
}
$report['result'] = 'passed'
$report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath "$base\reference.json" -Encoding utf8NoBOM
