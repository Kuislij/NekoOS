# Manage system generations of the separate NekoOS VM in the native WSL workspace.
[CmdletBinding()]
param(
    [ValidateSet('init', 'center', 'status', 'plan', 'check-release', 'prepare', 'activate', 'rollback', 'discard', 'forget-previous', 'verify', 'test', 'test-boot', 'test-disks', 'test-space', 'test-chain', 'test-packages', 'cache-plan', 'clean-cache', 'test-cache', 'test-cache-window', 'test-apps', 'test-center', 'test-window', 'apps')]
    [string]$Action = 'status',
    [switch]$ReplacePrevious,
    [switch]$Json,
    [switch]$NoCache,
    [switch]$Compact,
    [ValidateScript({$_ -cmatch '\A[0-9a-f]{64}\z'})]
    [string]$ConfirmCache,
    [ValidateRange(1, 86400)]
    [int]$BootTimeout,
    [string]$Distribution = 'Ubuntu',
    [string]$LinuxUser = 'neko',
    [string]$LinuxPath = '/home/neko/src/NekoOS',
    [ValidateSet('search', 'show', 'plan', 'list', 'install', 'remove', 'update')]
    [string]$AppAction,
    [string]$App,
    [switch]$PrepareCandidate
)

$ErrorActionPreference = 'Stop'
if ($Compact -and $Action -notin @('plan', 'prepare', 'test', 'test-space')) {
    throw '-Compact is valid only for plan, prepare, test or test-space.'
}
if ($PSBoundParameters.ContainsKey('ConfirmCache') -and $Action -ne 'clean-cache') {
    throw '-ConfirmCache is only valid for clean-cache.'
}
if ($Action -eq 'clean-cache' -and !$ConfirmCache) {
    throw 'Check -Action cache-plan first. Pass the reviewed confirmation with -Action clean-cache -ConfirmCache.'
}
$nekoArguments = @('-d', $Distribution, '-u', $LinuxUser, '--cd', $LinuxPath,
    '--', 'bash', 'os', 'arch')
if ($Action -eq 'apps') {
    if (!$AppAction -or $ReplacePrevious -or $NoCache -or $PSBoundParameters.ContainsKey('BootTimeout')) {
        throw 'Use apps with -AppAction and no system update flags.'
    }
    if ($AppAction -eq 'list' -and $App) { throw 'list does not take -App.' }
    if ($AppAction -notin @('search', 'list') -and !$App) { throw 'Provide an application ID with -App.' }
    if ($App -and ($App.StartsWith('-') -or $App -match '[\x00-\x1F]')) { throw 'Invalid application argument.' }
    if ($PrepareCandidate -and $AppAction -notin @('install', 'update', 'remove')) {
        throw 'Only install, update and remove can prepare a candidate.'
    }
    $nekoArguments += @('apps', '--managed', $AppAction.ToLowerInvariant())
    if ($App) { $nekoArguments += $App }
    if ($PrepareCandidate) { $nekoArguments += '--confirm' }
    if ($Json) { $nekoArguments += '--json' }
    & wsl.exe @nekoArguments
    exit $LASTEXITCODE
}
if ($AppAction -or $App -or $PrepareCandidate) { throw 'Application flags require -Action apps.' }
$nekoArguments += @('update', $Action.ToLowerInvariant())
if ($Compact) { $nekoArguments += '--compact' }
if ($ConfirmCache) { $nekoArguments += @('--confirm-cache', $ConfirmCache) }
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
