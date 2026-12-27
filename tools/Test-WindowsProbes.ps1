#requires -Version 7.3
# Only run with the trusted output of Build-WindowsProbes.ps1, never a downloaded directory.
[CmdletBinding()]
param([Parameter(Mandatory)] [string] $Kit)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $IsWindows) { throw 'Reference runs require Windows' }
$base = (Resolve-Path -LiteralPath $Kit).ProviderPath
$manifest = Get-Content -Raw -LiteralPath "$base\manifest.json" | ConvertFrom-Json -AsHashtable
if ($manifest.suite -cne 'neko-win32-1' -or $manifest.schema -ne 1) { throw 'Unknown fixture version' }
$utf8 = [Text.UTF8Encoding]::new($false, $true)
$original = 'NekoOS • Привет, мир!'
$edited = "$original — изменено в NekoPad"
$game = "Orbit Tiles 1.0`n2 1`n"
$vector = @('', 'a b', 'a"b', 'Мои проекты\Тест 01.txt', 'x&y|z;$(echo) %PATH% ! ^ < >', 'end \', 'путь\\"в')
$argBytes = ($vector | ForEach-Object { "$($utf8.GetByteCount($_)):$_`n" }) -join ''
[byte[]]$payload = @(0..255) * 4
function Get-ProbeDigest([byte[]] $Bytes) {
    return [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($Bytes)).ToLowerInvariant()
}
function Confirm-ProbeFile([string] $File, [string] $Expected) {
    if ((Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Expected) {
        throw "Unexpected file content in $File"
    }
}
function Invoke-ProbeCase {
    param([string] $Name, [string] $Binary, [string[]] $Arguments, [int] $Code = 0,
          [byte[]] $StdinBytes = @(), [byte[]] $StdoutBytes = @(), [byte[]] $StderrBytes = @())
    $psi = [Diagnostics.ProcessStartInfo]::new("$root\$Binary")
    $psi.WorkingDirectory = $root
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $psi.RedirectStandardError = $psi.RedirectStandardInput = $true
    foreach ($arg in $Arguments) { $psi.ArgumentList.Add($arg) }
    $process = [Diagnostics.Process]::Start($psi)
    $outStream = [IO.MemoryStream]::new()
    $errStream = [IO.MemoryStream]::new()
    try {
        $outTask = $process.StandardOutput.BaseStream.CopyToAsync($outStream)
        $errTask = $process.StandardError.BaseStream.CopyToAsync($errStream)
        $process.StandardInput.BaseStream.Write($StdinBytes, 0, $StdinBytes.Length)
        $process.StandardInput.Close()
        if (-not $process.WaitForExit(20000)) {
            $process.Kill($true)
            throw "Timed out in $Name"
        }
        $outTask.GetAwaiter().GetResult() | Out-Null
        $errTask.GetAwaiter().GetResult() | Out-Null
        $sample = [ordered]@{
            exit = $process.ExitCode
            stdout = Get-ProbeDigest $outStream.ToArray()
            stderr = Get-ProbeDigest $errStream.ToArray()
        }
        if ($sample.exit -ne $Code -or $sample.stdout -cne (Get-ProbeDigest $StdoutBytes) -or
                $sample.stderr -cne (Get-ProbeDigest $StderrBytes)) {
            throw "$arch/$Name expected code $Code, got $($sample.exit), stdout=$($sample.stdout), stderr=$($sample.stderr)"
        }
        $cases[$Name] = $sample
        Write-Host "$arch $Name OK ($Code)"
    } finally {
        $process.Dispose()
        $outStream.Dispose()
        $errStream.Dispose()
    }
}
$run = [ordered]@{
    schema = 1
    suite = $manifest.suite
    environment = 'windows-host'
    build = [Environment]::OSVersion.Version.ToString()
    arch = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
    measured_utc = [datetime]::UtcNow.ToString('o')
    fixture = $manifest
    display = 'Win32 hidden controls and GDI memory bitmap'
    argv = $vector
    payload_sha256 = Get-ProbeDigest $payload
    samples = [ordered]@{}
}
foreach ($arch in 'x86','x64') {
    $root = "$base\reference-$arch"
    if (Test-Path -LiteralPath $root) { throw "Use a fresh build directory ($root already exists)" }
    [void] (New-Item -ItemType Directory -Path "$root\kit")
    $hashes = $manifest.binaries[$arch]
    foreach ($name in 'Probe.exe','NekoPad.exe','NekoPad2.exe','Setup.exe','Game.exe') {
        Copy-Item -LiteralPath "$base\$arch\kit\$name" -Destination "$root\kit\$name"
        Confirm-ProbeFile "$root\kit\$name" $hashes[$name]
    }
    [IO.File]::WriteAllText("$root\.neko-test-root", 'NekoOS QA 1', $utf8)
    $cases = [ordered]@{}
    Invoke-ProbeCase 'arguments' 'kit\Probe.exe' (@('--args') + $vector) 0 @() $utf8.GetBytes($argBytes)
    Invoke-ProbeCase 'binary' 'kit\Probe.exe' @('--echo') 37 $payload $payload $utf8.GetBytes("neko-stderr`n")
    Invoke-ProbeCase 'wide' 'kit\Probe.exe' @('--wide-exit') 4660
    Invoke-ProbeCase 'create' 'kit\Probe.exe' @('--write')
    Invoke-ProbeCase 'no-clobber' 'kit\Probe.exe' @('--write') 72
    Invoke-ProbeCase 'original' 'kit\Probe.exe' @('--read') 0 @() $utf8.GetBytes($original)
    Invoke-ProbeCase 'install' 'kit\Setup.exe' @('--install')
    Confirm-ProbeFile "$root\Installed\NekoPad.exe" $hashes['NekoPad.exe']
    Confirm-ProbeFile "$root\Installed\Game.exe" $hashes['Game.exe']
    Invoke-ProbeCase 'edit' 'Installed\NekoPad.exe' @('--save')
    Invoke-ProbeCase 'read' 'kit\Probe.exe' @('--read') 0 @() $utf8.GetBytes($edited)
    Invoke-ProbeCase 'play' 'kit\Game.exe' @('--save')
    Invoke-ProbeCase 'load' 'Installed\Game.exe' @('--verify')
    Invoke-ProbeCase 'update' 'kit\Setup.exe' @('--update')
    Confirm-ProbeFile "$root\Installed\NekoPad.exe" $hashes['NekoPad2.exe']
    Invoke-ProbeCase 'reopen' 'Installed\NekoPad.exe' @('--verify')
    Invoke-ProbeCase 'remove' 'kit\Setup.exe' @('--remove')
    if (Test-Path -LiteralPath "$root\Installed") { throw 'Uninstall left files behind' }
    Invoke-ProbeCase 'uninstalled-document' 'kit\NekoPad.exe' @('--verify')
    Invoke-ProbeCase 'uninstalled-save' 'kit\Game.exe' @('--verify')
    $documentHash = Get-ProbeDigest $utf8.GetBytes($edited)
    $saveHash = Get-ProbeDigest $utf8.GetBytes($game)
    Confirm-ProbeFile "$root\Мои проекты\Тест 01.txt" $documentHash
    Confirm-ProbeFile "$root\Мои проекты\Orbit.sav" $saveHash
    $run.samples[$arch] = [ordered]@{ cases = $cases; document_sha256 = $documentHash; save_sha256 = $saveHash }
}
$run.result = 'passed'
$run | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath "$base\reference.json" -Encoding utf8NoBOM
