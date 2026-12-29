# Windows-side contract. No WSL distro is used in this test.
$ErrorActionPreference = 'Stop'
$entry = Join-Path (Split-Path -Parent $PSScriptRoot) 'Manage-NekoOS.ps1'
$distro = 'Neko-Does-Not-Exist-' + [Guid]::NewGuid().ToString('N')
$token = '7a' * 32

function wsl.exe {
    if ($args[1] -ne $distro) { throw 'Unexpected WSL distribution' }
    $global:LASTEXITCODE = 0
    Write-Output ($args -join ' ')
}

function Test-NekoRefusedArguments([string]$Operation, [string]$Value) {
    $flags = @{ Distribution = $distro; Action = $Operation }
    if ($Value) { $flags.ConfirmCache = $Value }
    $rejected = $false
    try { & $entry @flags | Out-Null } catch { $rejected = $true }
    if (!$rejected) { throw "Accepted an unsupported confirmation for $Operation" }
}

Test-NekoRefusedArguments 'clean-cache' ''
Test-NekoRefusedArguments 'clean-cache' 'abc'
Test-NekoRefusedArguments 'clean-cache' ($token + 'x')
Test-NekoRefusedArguments 'clean-cache' ($token.ToUpperInvariant())
Test-NekoRefusedArguments 'cache-plan' $token
Test-NekoRefusedArguments 'test-cache-window' $token
Test-NekoRefusedArguments 'activate' $token
Test-NekoRefusedArguments 'apps' $token
$plan = & $entry -Distribution $distro -Action cache-plan -Json
if (!$plan.EndsWith('-- bash os arch update cache-plan')) { throw 'Unexpected cache preview arguments' }
$clean = & $entry -Distribution $distro -Action clean-cache -ConfirmCache $token
if (!$clean.EndsWith("-- bash os arch update clean-cache --confirm-cache $token")) {
    throw 'Confirmation was not forwarded exactly once'
}
$qa = & $entry -Distribution $distro -Action test-space
if (!$qa.EndsWith('-- bash os arch update test-space')) { throw 'Unexpected space test arguments' }
$storage = & $entry -Distribution $distro -Action test-cache-window
if (!$storage.EndsWith('-- bash os arch update test-cache-window')) { throw 'Unexpected cache window test arguments' }
Write-Host 'NEKO_CACHE_SETTINGS_PASSED'
