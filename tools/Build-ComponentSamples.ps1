#requires -Version 7.3
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $OutputDirectory,
    [string] $SourceDirectory = "$PSScriptRoot\..\compat\windows\components\fixtures",
    [string] $Studio = "$env:ProgramFiles\Microsoft Visual Studio\2022\Community",
    [string] $ToolsVersion = '14.44.35207',
    [string] $Sdk = "${env:ProgramFiles(x86)}\Windows Kits\10",
    [string] $SdkVersion = '10.0.26100.0',
    [string] $Core = "${env:ProgramFiles(x86)}\dotnet\shared\Microsoft.NETCore.App\8.0.34"
)
# Compile only. Neither the test programs nor a redistributable are installed.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $IsWindows) { throw 'Use an MSVC and Roslyn build host' }
$src = (Resolve-Path -LiteralPath $SourceDirectory).ProviderPath
$out = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $out) { throw 'A new test directory is required' }
$msvc = "$Studio\VC\Tools\MSVC\$ToolsVersion"
$csc = "$Studio\MSBuild\Current\Bin\Roslyn\csc.exe"
$classic = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\mscorlib.dll"
$record = [ordered]@{
    schema = 1
    suite = 'neko-components-1'
    compiler = (Get-Item -LiteralPath "$msvc\bin\Hostx64\x64\cl.exe").VersionInfo.FileVersion
    sdk = $SdkVersion
    roslyn = (Get-Item -LiteralPath $csc).VersionInfo.FileVersion
    core = Split-Path -Leaf $Core
    sources = [ordered]@{}
    outputs = [ordered]@{}
}
foreach ($name in 'count.c','editor.c','start.c','Counter.cs','Classic.exe.config','Modern.runtimeconfig.json','extra.manifest') {
    $record.sources[$name] = (Get-FileHash -LiteralPath "$src\$name" -Algorithm SHA256).Hash.ToLowerInvariant()
}
$old = @{}
foreach ($name in 'PATH','INCLUDE','LIB','CL','_CL_','LINK','_LINK_','TEMP','TMP') {
    $old[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
try {
    [void] (New-Item -ItemType Directory -Path $out)
    $env:CL = $env:_CL_ = $env:LINK = $env:_LINK_ = $null
    $env:INCLUDE = "$msvc\include;$Sdk\Include\$SdkVersion\ucrt;$Sdk\Include\$SdkVersion\um;$Sdk\Include\$SdkVersion\shared"
    $env:TMP = $env:TEMP = $out
    $flags = @('/nologo','/std:c17','/W4','/WX','/utf-8','/O2','/GS','/guard:cf')
    $link = @('/Brepro','/INCREMENTAL:NO','/DYNAMICBASE','/NXCOMPAT','/GUARD:CF','/MANIFEST:EMBED')
    foreach ($arch in 'x86','x64') {
        $bin = "$msvc\bin\Hostx64\$arch"
        $env:PATH = "$bin;$msvc\bin\Hostx64\x64;$Sdk\bin\$SdkVersion\x64;$($old.PATH)"
        $env:LIB = "$msvc\lib\$arch;$Sdk\Lib\$SdkVersion\ucrt\$arch;$Sdk\Lib\$SdkVersion\um\$arch"
        $base = "$out\$arch"
        [void] (New-Item -ItemType Directory -Path $base)
        foreach ($version in 1,2) {
            $folder = "$base\v$version"
            [void] (New-Item -ItemType Directory -Path $folder)
            & "$bin\cl.exe" @flags /MT /LD "/DVERSION=$version" "/Fo$folder\count.obj" "/Fe$folder\NoteMath.dll" "$src\count.c" /link @link "/IMPLIB:$folder\NoteMath.lib"
            if ($LASTEXITCODE) { throw "Component $arch v$version failed" }
        }
        foreach ($mode in 'MT','MD') {
            $name = if ($mode -eq 'MT') { 'Editor' } else { 'Shared' }
            & "$bin\cl.exe" @flags "/$mode" "/Fo$base\$name.obj" "/Fe$base\$name.exe" "$src\editor.c" /link @link "$base\v1\NoteMath.lib" delayimp.lib /DELAYLOAD:NoteMath.dll
            if ($LASTEXITCODE) { throw "Editor $arch $mode failed" }
        }
        & "$bin\cl.exe" @flags /MD "/Fo$base\Start.obj" "/Fe$base\Start.exe" "$src\start.c" /link @link
        if ($LASTEXITCODE) { throw "Bootstrap $arch failed" }
        Copy-Item -LiteralPath "$src\extra.manifest" -Destination "$base\Start.exe.manifest"
    }
    $base = "$out\managed"
    [void] (New-Item -ItemType Directory -Path $base)
    $options = @('/nologo','/noconfig','/nostdlib+','/warnaserror+','/deterministic+','/debug-','/optimize+','/target:exe')
    & $csc @options /platform:anycpu "/reference:$classic" "/out:$base\Classic.exe" "$src\Counter.cs"
    if ($LASTEXITCODE) { throw 'Classic compiler failed' }
    & $csc @options /platform:x64 "/reference:$Core\System.Private.CoreLib.dll" "/reference:$Core\System.Runtime.dll" "/reference:$Core\System.Console.dll" "/out:$base\Modern.dll" "$src\Counter.cs"
    if ($LASTEXITCODE) { throw 'Modern compiler failed' }
    foreach ($name in 'Classic.exe.config','Modern.runtimeconfig.json') {
        Copy-Item -LiteralPath "$src\$name" -Destination "$base\$name"
    }
    foreach ($arch in 'x86','x64','managed') {
        $names = if ($arch -eq 'managed') { 'Classic.exe','Classic.exe.config','Modern.dll','Modern.runtimeconfig.json' }
                 else { 'Start.exe','Start.exe.manifest','Editor.exe','Shared.exe','v1/NoteMath.dll','v2/NoteMath.dll' }
        foreach ($name in $names) {
            $record.outputs["$arch/$name"] = (Get-FileHash -LiteralPath "$out\$arch\$name" -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
    $record | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath "$out\manifest.json" -Encoding utf8NoBOM
} finally {
    foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name], 'Process') }
}
