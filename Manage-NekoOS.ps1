# Manage system generations of the separate NekoOS VM in the native WSL workspace.
[CmdletBinding()]
param(
    [ValidateSet('init', 'status', 'plan', 'check-release', 'prepare', 'activate', 'rollback', 'discard', 'forget-previous', 'verify', 'test', 'test-boot', 'test-disks', 'test-chain', 'test-packages')]
    [string]$Action = 'status',
    [switch]$ReplacePrevious,
    [switch]$Json,
    [string]$Distribution = 'Ubuntu',
    [string]$LinuxUser = 'neko',
    [string]$LinuxPath = '/home/neko/src/NekoOS'
)

$ErrorActionPreference = 'Stop'
$nekoArguments = @('-d', $Distribution, '-u', $LinuxUser, '--cd', $LinuxPath,
    '--', 'bash', 'os', 'arch', 'update', $Action)
if ($ReplacePrevious) {
    if ($Action -ne 'activate') { throw '-ReplacePrevious is valid only with activate.' }
    $nekoArguments += '--replace-previous'
}
if ($Action -eq 'plan' -and -not $Json) { $nekoArguments += '--summary' }
if ($Json -and $Action -notin @('plan', 'status')) { throw '-Json is valid only with plan or status.' }
& wsl.exe @nekoArguments
exit $LASTEXITCODE
