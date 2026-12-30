#requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $OutputDirectory,
    [string] $SourceDirectory = "$PSScriptRoot\..\compat\windows\probes\tide",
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
    suite = 'neko-tide-1'
    compiler = (Get-Item -LiteralPath "$Msvc\bin\Hostx64\x64\cl.exe").VersionInfo.FileVersion
    sdk = $SdkVersion
    sources = [ordered]@{}
    binaries = [ordered]@{}
}
function Get-TideHash([string] $Path) {
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
$report.sources['tide.cpp'] = Get-TideHash "$source\tide.cpp"
$report.windows = [Environment]::OSVersion.Version.ToString()
$report.observations = [ordered]@{}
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
        [void] (New-Item -ItemType Directory -Path $out)
        $exe = "$out\Tide.exe"
        $flags = @('/nologo','/std:c++20','/permissive-','/EHsc','/utf-8','/W4','/WX','/O2','/MT','/GS',
                   '/guard:cf','/DUNICODE','/D_UNICODE')
        & "$bin\cl.exe" @flags "/Fo$out\Tide.obj" "/Fe$exe" "$source\tide.cpp" /link /SUBSYSTEM:CONSOLE /Brepro /INCREMENTAL:NO /DYNAMICBASE /NXCOMPAT /GUARD:CF winmm.lib
        if ($LASTEXITCODE -ne 0) { throw "Compilation failed for $arch" }
        $report.binaries[$arch] = Get-TideHash $exe
        if ((Get-TideHash "$source\tide.cpp") -ne $report.sources['tide.cpp']) { throw 'Changed source' }
        $bits = if ($arch -eq 'x86') { 32 } else { 64 }
        $trials = @()
        foreach ($attempt in 1..2) {
            $raw = & $exe
            if ($LASTEXITCODE -ne 0) { throw "Clock measurement failed for $arch" }
            $data = $raw | ConvertFrom-Json -AsHashtable
            if ($data.bits -ne $bits -or $data.length -ne 96000) {
                throw 'Unexpected player or duration'
            }
            $trials += ,$data
        }
        if ($report.binaries[$arch] -ne (Get-TideHash $exe)) { throw 'Changed executable' }
        $report.observations[$arch] = $trials
    }
    $json = $report | ConvertTo-Json -Depth 9 -Compress
    [IO.File]::WriteAllText("$base\reference.json", $json + "`n", [Text.UTF8Encoding]::new($false))
} finally {
    foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name], 'Process') }
}
