#requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $OutputDirectory,
    [string] $SourceDirectory = "$PSScriptRoot\..\compat\windows\probes\harbor",
    [string] $Msvc = "$env:ProgramFiles\Microsoft Visual Studio\2022\Community\VC\Tools\MSVC\14.44.35207",
    [string] $Sdk = "${env:ProgramFiles(x86)}\Windows Kits\10",
    [string] $SdkVersion = '10.0.26100.0'
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $IsWindows) { throw 'Use PowerShell on Windows with MSVC and the Windows SDK' }
if (-not [IO.Path]::IsPathFullyQualified($OutputDirectory)) { throw 'An absolute output path is required' }
$source = (Resolve-Path -LiteralPath $SourceDirectory).ProviderPath
$base = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $base) { throw "Use a new output directory ($base already exists)" }
$old = @{}
foreach ($name in 'PATH','INCLUDE','LIB','CL','_CL_','LINK','_LINK_','TEMP','TMP') {
    $old[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$report = [ordered]@{
    schema = 1
    suite = 'neko-harbor-1'
    compiler = (Get-Item -LiteralPath "$Msvc\bin\Hostx64\x64\cl.exe").VersionInfo.FileVersion
    sdk = $SdkVersion
    sources = [ordered]@{}
    binaries = [ordered]@{}
}
function Get-HarborHash([string] $Path) {
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
foreach ($name in 'source.hpp','player.hpp','harbor.cpp') {
    $report.sources[$name] = Get-HarborHash "$source\$name"
}
try {
    [void] (New-Item -ItemType Directory -Path $base)
    $env:CL = $env:_CL_ = $env:LINK = $env:_LINK_ = $null
    $env:INCLUDE = "$base;$Msvc\include;$Sdk\Include\$SdkVersion\ucrt;$Sdk\Include\$SdkVersion\um;$Sdk\Include\$SdkVersion\shared;$Sdk\Include\$SdkVersion\winrt"
    $env:TMP = $env:TEMP = $base
    foreach ($arch in 'x86','x64') {
        $bin = "$Msvc\bin\Hostx64\$arch"
        $env:PATH = "$bin;$Msvc\bin\Hostx64\x64;$($old.PATH)"
        $env:LIB = "$Msvc\lib\$arch;$Sdk\Lib\$SdkVersion\ucrt\$arch;$Sdk\Lib\$SdkVersion\um\$arch"
        $out = "$base\$arch"
        [void] (New-Item -ItemType Directory -Path "$out\kit")
        $report.binaries[$arch] = [ordered]@{}
        foreach ($name in 'Harbor','Beacon') {
            $stream = [int] ($name -eq 'Beacon')
            $exe = "$out\kit\$name.exe"
            $flags = @('/nologo','/std:c++20','/permissive-','/EHsc','/utf-8','/W4','/WX','/O2','/MT','/GS',
                       '/guard:cf','/DUNICODE','/D_UNICODE',"/DBYTE_STREAM=$stream")
            $libraries = @('mfplat.lib','mfreadwrite.lib','mfuuid.lib','ole32.lib','user32.lib','gdi32.lib','winmm.lib')
            & "$bin\cl.exe" @flags "/Fo$out\$name.obj" "/Fe$exe" "$source\harbor.cpp" /link /SUBSYSTEM:WINDOWS /Brepro /INCREMENTAL:NO /DYNAMICBASE /NXCOMPAT /GUARD:CF @libraries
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
    foreach ($name in $report.sources.Keys) {
        if ((Get-HarborHash "$source\$name") -ne $report.sources[$name]) { throw "Changed source $name" }
    }
    $report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath "$base\manifest.json" -Encoding utf8NoBOM
} finally {
    foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name], 'Process') }
}
