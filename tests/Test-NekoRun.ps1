# Verify the ordinary launcher's arguments without starting WSL or a VM.
$ErrorActionPreference = 'Stop'
$entry = Join-Path (Split-Path -Parent $PSScriptRoot) 'Start-NekoOS.ps1'
$distro = 'Neko-Does-Not-Exist-' + [Guid]::NewGuid().ToString('N')
$seen = [Collections.Generic.List[string]]::new()

function wsl.exe {
    if ($args[1] -ne $distro) { throw 'Unexpected WSL distribution' }
    $seen.Add(($args -join ' '))
    $global:LASTEXITCODE = 0
}

& $entry -Distribution $distro -ProfileName video -Offline -Uefi -Cpus 4
& $entry -Distribution $distro -ProfileName video
& $entry -Distribution $distro -Cpus 2 -Headless
if ($seen.Count -ne 3 -or
    !$seen[0].EndsWith('-- bash os arch run --cpus 4 --profile video --offline --uefi') -or
    !$seen[1].EndsWith('-- bash os arch run --profile video') -or
    !$seen[2].EndsWith('-- bash os arch run --cpus 2 --headless')) {
    throw 'Unexpected virtual CPU arguments'
}
foreach ($options in @(@{Build = $true}, @{Test = $true}, @{Managed = $true}, @{Iso = $true},
                        @{Cpus = '3'}, @{Cpus = '2,sockets=3'})) {
    if (!$options.ContainsKey('Cpus')) { $options.Cpus = '4' }
    $refused = $false
    try { & $entry -Distribution $distro @options } catch { $refused = $true }
    if (!$refused -or $seen.Count -ne 3) { throw 'Unexpected VM launch with unsupported CPU arguments' }
}
Write-Output 'NEKO_RUN_CPUS_PASSED'
