# Windows-only test. Construct the actual controls without opening a window, connecting or launching Explorer.
$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'Get-NekoOSLive.ps1')
$probe = @{ state = 'missing'; selected = ''; transfers = 0; stop = $false }

function Get-NekoLiveOffer([string]$Branch, [scriptblock]$Progress, [switch]$Gpu) {
    $null = & $Progress 'Metadata' 0 0
    return [PSCustomObject]@{
        Profile = $(if ($Gpu) { 'live-gpu' } else { 'live' })
        State = $probe.state; Commit = ('0' * 40); Created = [DateTimeOffset]::UtcNow
        Branch = $Branch; Run = 42; Number = 7; Bytes = 2GB; Expires = [DateTimeOffset]::UtcNow.AddDays(1)
    }
}
function Save-NekoLiveOffer($Offer, [string]$Directory, [scriptblock]$Progress) {
    $probe.transfers++
    if ($probe.stop) { $job.cancel = $true }
    $null = & $Progress 'ZIP' 1024 2048
    return [PSCustomObject]@{Path = (Join-Path $Directory 'fixture.iso'); Sha256 = ('a' * 64)}
}
function Open-NekoLiveResult([string]$Path) { $probe.selected = $Path }
function Show-NekoLiveDialog($Form) {
    if ($Form.Visible -or $save.Enabled -or $ref.Text -cne 'main') { throw 'Unexpected initial state.' }
    Invoke-LiveAction $false
    if ($save.Enabled -or $summary.Text -notmatch 'Архива на GitHub') { throw "Missing $($feedback.Text)" }
    $probe.state = 'ready'
    Invoke-LiveAction $false
    if (!$save.Enabled -or $summary.Text -notmatch '000000000000' -or $feedback.Text -notmatch 'ГиБ') {
        throw "Offer $($feedback.Text)"
    }
    if ($gpuToggle.Checked -or $job.offer.Profile -cne 'live') { throw 'Wrong default profile.' }
    $gpuToggle.Checked = $true
    if ($save.Enabled -or $job.offer -or $summary.Text) { throw 'Stale selection retained after profile change.' }
    Invoke-LiveAction $false
    if (!$save.Enabled -or $job.offer.Profile -cne 'live-gpu' -or $summary.Text -notmatch 'Live GPU') {
        throw 'Missing Live GPU offer.'
    }
    $ref.Text = 'preview'
    if ($save.Enabled -or $job.offer) { throw 'Stale selection retained after branch change.' }
    Invoke-LiveAction $false
    $probe.stop = $true
    Invoke-LiveAction $true
    if ($probe.selected -or $job.saved -or $bar.Value -or $feedback.Text -notmatch 'отменена') {
        throw "Cancellation $($feedback.Text)"
    }
    $probe.stop = $false
    Invoke-LiveAction $true
    if ($probe.selected -notlike '*fixture.iso' -or $bar.Value -ne 100 -or !$save.Enabled) {
        throw "Save $($feedback.Text)"
    }
    Invoke-LiveAction $true
    if ($probe.transfers -ne 2) { throw 'Revealing the saved file downloaded it again.' }
    $gpuToggle.Checked = $false
    if ($job.saved -or $save.Enabled -or $job.offer -or $bar.Value) { throw 'Stale download after profile change.' }
    Invoke-LiveAction $false
    if (!$save.Enabled -or $job.offer.Profile -cne 'live' -or $summary.Text -match 'Live GPU') {
        throw 'Missing standard Live offer after returning.'
    }
    Write-Output 'NEKO_LIVE_WINDOW_PASSED'
}
Show-NekoLiveWindow
