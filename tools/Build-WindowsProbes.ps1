#requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $OutputDirectory,
    [switch] $Games,
    [switch] $Trace,
    [switch] $Native,
    [switch] $Pair,
    [switch] $Collisions,
    [switch] $LocalFiles,
    [switch] $Documents,
    [switch] $Seamless,
    [string] $SourceDirectory = "$PSScriptRoot\..\compat\windows\probes",
    [string] $Msvc = "$env:ProgramFiles\Microsoft Visual Studio\2022\Community\VC\Tools\MSVC\14.44.35207",
    [string] $Sdk = "${env:ProgramFiles(x86)}\Windows Kits\10",
    [string] $SdkVersion = '10.0.26100.0'
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $IsWindows) { throw 'Use PowerShell on Windows with MSVC and the Windows SDK' }
if (@($Games, $Trace, $Native, $Pair, $Collisions, $LocalFiles, $Documents, $Seamless | Where-Object { $_.IsPresent }).Count -gt 1) {
    throw 'Use a separate directory for each suite'
}
$source = (Resolve-Path -LiteralPath $SourceDirectory).ProviderPath
$base = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $base) { throw "Use a new output directory ($base already exists)" }
$old = @{}
foreach ($name in 'PATH','INCLUDE','LIB','CL','_CL_','LINK','_LINK_','TEMP','TMP') {
    $old[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$report = [ordered]@{
    schema = 1
    suite = $(if ($Collisions) { 'neko-collisions-1' } elseif ($Pair) { 'neko-pair-1' } elseif ($Seamless) { 'neko-seamless-1' } elseif ($Documents) { 'neko-documents-1' } elseif ($LocalFiles) { 'neko-local-1' } elseif ($Native) { 'neko-native-1' } elseif ($Trace) { 'neko-trace-1' } elseif ($Games) { 'neko-lantern-1' } else { 'neko-win32-1' })
    compiler = (Get-Item -LiteralPath "$Msvc\bin\Hostx64\x64\cl.exe").VersionInfo.FileVersion
    sdk = $SdkVersion
    sources = [ordered]@{}
    binaries = [ordered]@{}
}
$files = if ($Collisions) {
    [ordered]@{ 'Desk'='pair/desk'; 'Relay'='pair/relay'; 'Gauge'='gauge/gauge' }
} elseif ($Pair) {
    [ordered]@{ 'Desk'='pair/desk'; 'Relay'='pair/relay' }
} elseif ($Seamless) {
    [ordered]@{ 'Folio'='seamless/folio'; 'Tally'='seamless/tally'; 'Guide'='seamless/guide' }
} elseif ($Documents) {
    [ordered]@{ 'Direct'='documents/direct'; 'Swap'='documents/swap' }
} elseif ($LocalFiles) {
    [ordered]@{ 'Leaf'='local/leaf'; 'Wizard'='local/wizard' }
} elseif ($Native) {
    [ordered]@{ 'Upper'='native/upper'; 'Append'='native/append' }
} elseif ($Trace) {
    [ordered]@{ 'Trace'='trace' }
} elseif ($Games) {
    [ordered]@{ 'Game'='games/lantern'; 'Setup'='games/install' }
} else {
    [ordered]@{ 'Probe'='console'; 'NekoPad'='editor'; 'NekoPad2'='editor'; 'Game'='game'; 'Setup'='setup' }
}
$header = if ($Pair -or $Collisions) { 'pair/pair.h' } elseif ($Seamless) { 'seamless/desk.h' } elseif ($Documents) { 'documents/document.h' } elseif ($LocalFiles) { 'local/common.h' } elseif ($Native) { 'native/io.h' } else { 'fixture.h' }
$sources = @($header) + @($files.Values | Select-Object -Unique | ForEach-Object { "$_.c" })
foreach ($name in $sources) {
    $report.sources[$name] = (Get-FileHash -LiteralPath "$source\$name" -Algorithm SHA256).Hash.ToLowerInvariant()
}
try {
    [void] (New-Item -ItemType Directory -Path $base)
    $env:CL = $env:_CL_ = $env:LINK = $env:_LINK_ = $null
    $env:INCLUDE = "$Msvc\include;$Sdk\Include\$SdkVersion\ucrt;$Sdk\Include\$SdkVersion\um;$Sdk\Include\$SdkVersion\shared"
    $env:TMP = $env:TEMP = $base
    $noCrt = $Native -or $Pair -or $Collisions
    $targets = if ($noCrt) { 'x64' } else { 'x86','x64' }
    foreach ($arch in $targets) {
        $bin = "$Msvc\bin\Hostx64\$arch"
        $env:PATH = "$bin;$Msvc\bin\Hostx64\x64;$($old.PATH)"
        $env:LIB = "$Msvc\lib\$arch;$Sdk\Lib\$SdkVersion\ucrt\$arch;$Sdk\Lib\$SdkVersion\um\$arch"
        $out = "$base\$arch"
        [void] (New-Item -ItemType Directory -Path "$out\kit")
        $report.binaries[$arch] = [ordered]@{}
        foreach ($name in $files.Keys) {
            $inputFile = "$source\$($files[$name]).c"
            $exe = "$out\kit\$name.exe"
            $flags = @('/nologo','/std:c17','/W4','/WX','/utf-8','/O2','/MT','/GS')
            # The no-CRT fixtures have no CRT load configuration.
            # Keep compiler and linker CFG options paired on the regular suites.
            if (-not $noCrt) { $flags += '/guard:cf' }
            if ($name -eq 'NekoPad2') { $flags += '/DSECOND_BUILD' }
            $link = if ($noCrt) {
                '/NODEFAULTLIB','/ENTRY:probe_main','/SUBSYSTEM:CONSOLE','/FILEALIGN:4096','kernel32.lib'
            } else { '/GUARD:CF','user32.lib','gdi32.lib','shell32.lib' }
            if ($Pair -or $Collisions) { $link += 'advapi32.lib' }
            & "$bin\cl.exe" @flags "/Fo$out\$name.obj" "/Fe$exe" $inputFile /link /Brepro /INCREMENTAL:NO /DYNAMICBASE /NXCOMPAT @link
            if ($LASTEXITCODE -ne 0) { throw "Compilation failed for $arch/$name" }
            $data = [IO.File]::ReadAllBytes($exe)
            $offset = [BitConverter]::ToInt32($data, 0x3c)
            $machine = [BitConverter]::ToUInt16($data, $offset + 4)
            $expected = if ($arch -eq 'x86') { 0x14c } else { 0x8664 }
            if ($machine -ne $expected -or [BitConverter]::ToUInt32($data, $offset) -ne 0x4550) {
                throw "Unexpected executable format for $arch/$name"
            }
            $report.binaries[$arch]["$name.exe"] = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
    $report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath "$base\manifest.json" -Encoding utf8NoBOM
} finally {
    foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name], 'Process') }
}
