# Launch the Arch desktop from its Linux workspace in WSL2.
[CmdletBinding()]
param(
    [switch]$Build,
    [switch]$Test,
    [switch]$Headless,
    [switch]$Offline,
    [ValidatePattern('^[a-z0-9][a-z0-9_-]{0,47}$')]
    [string]$ProfileName,
    [ValidatePattern('^[a-z0-9][a-z0-9_-]{0,47}$')]
    [string]$NewProfile,
    [switch]$Uefi,
    [switch]$Iso,
    [switch]$Usb,
    [switch]$Managed,
    [ValidateRange(1, 86400)]
    [int]$BootTimeout,
    [string]$Distribution = 'Ubuntu',
    [string]$LinuxUser = 'neko',
    [string]$LinuxPath = '/home/neko/src/NekoOS',
    [switch]$RequireHttps,
    [switch]$NetworkCases,
    [ValidateSet('2', '4')]
    [string]$Cpus
)

$ErrorActionPreference = 'Stop'
if ($Build -and $Test) {
    throw 'Choose either -Build or -Test.'
}
$nekoAction = if ($Build) { 'build' } elseif ($Test) { 'test' } else { 'run' }
if ($Managed -and ($Iso -or $Usb -or $Build)) {
    throw '-Managed selects the separate managed VM. Use Manage-NekoOS.ps1 for its initialization and updates.'
}
if ($Managed -and $Test -and $Uefi) { throw 'The managed update test already checks BIOS and UEFI.' }
$nekoArguments = @('-d', $Distribution, '-u', $LinuxUser, '--cd', $LinuxPath,
    '--', 'bash', 'os', 'arch')
if ($Iso) { $nekoArguments += 'iso' }
if ($Managed) { $nekoArguments += 'update' }
$nekoArguments += $nekoAction
if ($PSBoundParameters.ContainsKey('Cpus')) {
    if ($Build -or $Test -or $Iso -or $Managed) { throw '-Cpus applies to ordinary VM runs only.' }
    $nekoArguments += @('--cpus', $Cpus)
}
if ($PSBoundParameters.ContainsKey('BootTimeout')) {
    if (!$Managed -or $Test) { throw '-BootTimeout selects the first managed boot only.' }
    $nekoArguments += @('--timeout', "$BootTimeout")
}
if ($ProfileName -or $NewProfile) {
    if ($ProfileName -and $NewProfile) { throw 'Choose either -ProfileName or -NewProfile.' }
    if ($Build -or $Test -or $Iso -or $Managed) { throw 'Named profiles apply to ordinary VM runs only.' }
    if ($NewProfile) { $nekoArguments += @('--new-profile', $NewProfile) }
    else { $nekoArguments += @('--profile', $ProfileName) }
}
if ($Offline) {
    if ($Build -or $Iso -or $Managed) { throw '-Offline applies to the ordinary VM only.' }
    $nekoArguments += '--offline'
}
if ($RequireHttps -or $NetworkCases) {
    if (!$Test -or $Iso -or $Managed -or $Offline) { throw 'Network checks require an ordinary online -Test.' }
    if ($NetworkCases -and ($Uefi -or $RequireHttps)) { throw '-NetworkCases selects its own firmware and checks.' }
    if ($NetworkCases) { $nekoArguments += @('--no-build', '--network-cases') }
    if ($RequireHttps) { $nekoArguments += @('--no-build', '--require-https') }
}
if ($Headless) {
    if ($Build) { throw '-Headless selects VM display; use it with run or -Test.' }
    if (-not ($Managed -and $Test)) { $nekoArguments += '--headless' }
}
if ($Uefi) {
    if ($Build) { throw '-Uefi selects VM firmware; the builder prepares both BIOS and UEFI.' }
    if ($Iso -and $Test) { throw 'The ISO test already checks both BIOS and UEFI.' }
    $nekoArguments += '--uefi'
}
if ($Usb) {
    if (-not $Iso -or $Build -or $Test) { throw '-Usb selects a virtual USB medium for an ISO run.' }
    $nekoArguments += '--usb'
}
& wsl.exe @nekoArguments
exit $LASTEXITCODE
