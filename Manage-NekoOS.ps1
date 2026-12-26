# Manage system generations of the separate NekoOS VM in the native WSL workspace.
[CmdletBinding()]
param(
    [ValidateSet('init', 'status', 'plan', 'check-release', 'prepare', 'activate', 'rollback', 'discard', 'forget-previous', 'verify', 'test', 'test-boot', 'test-disks', 'test-chain', 'test-packages', 'cache-plan', 'clean-cache', 'test-cache')]
    [string]$Action = 'status',
    [switch]$ReplacePrevious,
    [switch]$Json,
    [switch]$NoCache,
    [ValidateRange(1, 86400)]
    [int]$BootTimeout,
    [string]$Distribution = 'Ubuntu',
    [string]$LinuxUser = 'neko',
    [string]$LinuxPath = '/home/neko/src/NekoOS'
)

$ErrorActionPreference = 'Stop'
$nekoArguments = @('-d', $Distribution, '-u', $LinuxUser, '--cd', $LinuxPath,
    '--', 'bash', 'os', 'arch', 'update', $Action)
if ($PSBoundParameters.ContainsKey('BootTimeout')) {
    if ($Action -ne 'verify') { throw '-BootTimeout is only valid for verify.' }
    $nekoArguments += @('--timeout', "$BootTimeout")
}
if ($ReplacePrevious) {
    if ($Action -ne 'activate') { throw '-ReplacePrevious is valid only with activate.' }
    $nekoArguments += '--replace-previous'
}
if ($NoCache) {
    if ($Action -notin @('prepare', 'plan')) { throw '-NoCache is valid only with prepare or plan.' }
    $nekoArguments += '--no-cache'
}
if ($Action -eq 'plan' -and -not $Json) { $nekoArguments += '--summary' }
if ($Json -and $Action -notin @('plan', 'status', 'cache-plan', 'clean-cache', 'check-release')) {
    throw '-Json is valid only with an inspection or cache action.'
}
& wsl.exe @nekoArguments
exit $LASTEXITCODE
