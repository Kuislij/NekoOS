#Requires -Version 7.3
# Only a new diskless test VM. Input is sent through VirtualBox's virtual
# keyboard and USB tablet, never through the Windows desktop.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$IsoDirectory,
    [ValidateRange(60,1800)][int]$BootTimeout = 360,
    [switch]$Network,
    [switch]$Graphics,
    [switch]$Frames,
    [switch]$AfterPrime,
    [switch]$WindowGpu,
    [switch]$Video,
    [ValidateSet('ac97','hda')][string]$AudioController = 'ac97',
    [switch]$BuildInfo,
    [switch]$SerialDiagnostics
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Import-Module (Join-Path $root 'scripts\NekoLive.psm1') -Force
$bundle = Get-NekoLiveBundle -IsoDirectory (Get-Item -LiteralPath $IsoDirectory).FullName
if ((Get-FileHash -LiteralPath $bundle.Path).Hash -ne $bundle.Sha256 -or $bundle.Path.StartsWith('\\')) {
    throw 'Expected a verified, Windows-local Live ISO.'
}
if ($AfterPrime -and (!$Frames -or $bundle.Info.profile -cne 'live-gpu')) {
    throw 'Use -AfterPrime with -Frames and a Live GPU ISO with return measurements.'
}
$manager = Join-Path (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Oracle\VirtualBox').InstallDir 'VBoxManage.exe'
$stage = Join-Path $root 'out\input'
[void][IO.Directory]::CreateDirectory($stage)
$tag = [Guid]::NewGuid().ToString('N')
$name = 'NekoOS-Test-' + $tag
$work = Join-Path $stage $tag
$source = Join-Path $PSScriptRoot 'arch_input_guest.py'
$guestFile = '/tmp/neko-input-' + $tag + '.py'
$account = @('--username=neko', '--password=neko')
$report = [ordered]@{
    schema = 1; result = 'incomplete'; iso = $bundle.Sha256; commit = $bundle.Info.git_commit
    windows = [Environment]::OSVersion.Version.ToString()
    observer = (Get-FileHash -LiteralPath $source).Hash.ToLowerInvariant()
    driver = (Get-FileHash -LiteralPath $PSCommandPath).Hash.ToLowerInvariant()
    input = 'VirtualBox API, USB tablet and PS/2 keyboard'; physical = $false
    fullscreen = 'not-tested'; host_scaling = 'not-tested'; network = 'offline'
    points = [ordered]@{}
}
$id = $null
$started = $false
$vbox = $null
$session = $null

function Invoke-InputManager {
    $out = & $manager @args 2>&1
    if ($LASTEXITCODE -ne 0) {
        $reason = ($out | Where-Object { $_ -notmatch 'password|username' } | Select-Object -Last 4) -join ' '
        throw "VirtualBox $($args[0]) failed ($LASTEXITCODE) $reason"
    }
    foreach ($line in $out) { if ($null -ne $line) { [string]$line } }
}

function Invoke-InputGuest([string]$Exe, [string[]]$Arguments) {
    $opts = @('guestcontrol', $id, 'run') + $account + @('--timeout=15000', '--wait-stdout',
        '--wait-stderr', "--exe=$Exe", '--') + $Arguments
    Invoke-InputManager @opts
}

function Read-InputGuest([string]$Action) {
    $lines = @(Invoke-InputGuest '/usr/bin/python3' @('-IB', $guestFile, $Action))
    $prefix = 'NEKO_INPUT_OBSERVED ' + $Action + ' '
    $row = @($lines | Where-Object { $_.StartsWith($prefix) })
    if ($row.Count -ne 1) {
        $reason = ($lines | Where-Object { $_ -notmatch 'password|username' } | Select-Object -Last 4) -join ' '
        throw "Missing guest observation $Action. $reason"
    }
    return $row[0].Substring($prefix.Length) | ConvertFrom-Json
}

function Wait-InputGuest([string]$Action, [scriptblock]$Ready, [int]$Seconds = 16) {
    $until = [DateTime]::UtcNow.AddSeconds($Seconds)
    $reason = 'not ready'
    do {
        try {
            $item = Read-InputGuest $Action
            if (& $Ready $item) { return $item }
            $reason = $item | ConvertTo-Json -Compress -Depth 6
        } catch { $reason = $_.Exception.Message }
        Start-Sleep -Milliseconds 400
    } while ([DateTime]::UtcNow -lt $until)
    throw "Timeout for $Action. $reason"
}

function Set-InputPoint([string]$Label, $Item) {
    $report.points[$Label] = $Item
    Write-Host "NEKO_VBOX_INPUT $Label $($Item.active) $($Item.screen -join 'x')"
}

function Save-InputScreen([string]$Label) {
    Invoke-InputManager controlvm $id screenshotpng (Join-Path $work "$Label.png") | Out-Null
}

function Set-InputDisplay([int]$Width, [int]$Height) {
    Invoke-InputManager controlvm $id setvideomodehint $Width $Height 32 | Out-Null
    $state = Wait-InputGuest view {param($p) $p.screen[0] -eq $Width -and $p.screen[1] -eq $Height} 35
    Start-Sleep -Milliseconds 800
    return Read-InputGuest view
}

function Send-InputKeys([string]$Hex) {
    $codes = $Hex.Split(' ')
    Invoke-InputManager controlvm $id keyboardputscancode @codes | Out-Null
    Start-Sleep -Milliseconds 240
}

function Send-InputMouse([int]$X, [int]$Y, [int]$Buttons = 0, [int]$Wheel = 0) {
    if ($X -lt 0 -or $Y -lt 0 -or $X -ge 1280 -or $Y -ge 800) { throw 'Pointer outside test screen' }
    $session.Console.Mouse.PutMouseEventAbsolute(($X + 1), ($Y + 1), $Wheel, 0, $Buttons)
    Start-Sleep -Milliseconds 95
}

function Select-InputText([int]$X, [int]$Y, [string]$Code) {
    Send-InputMouse $X $Y
    Send-InputMouse $X $Y 1
    Send-InputMouse $X $Y
    Send-InputKeys 'e0 47 e0 c7'
    Send-InputKeys $Code
    Send-InputKeys '1d 1f 9f 9d'
}

function Test-InputTrace {
    [void](Set-InputDisplay 1280 800)
    $initial = Read-InputGuest begin
    Set-InputPoint initial $initial
    $before = $initial.windows.thunar
    $x = $before[0] + 175
    $y = $before[1] - 12
    Send-InputMouse $x $y
    $moved = Read-InputGuest view
    Set-InputPoint moved $moved
    if ([Math]::Abs($moved.pointer[0] - $x) -gt 3 -or [Math]::Abs($moved.pointer[1] - $y) -gt 3) {
        throw 'Virtual tablet position differs from X11'
    }
    try {
        Send-InputMouse $x $y 1
        foreach ($i in 1..8) { Send-InputMouse ($x + 16 * $i) ($y + 10 * $i) 1 }
    } finally { Send-InputMouse ($x + 128) ($y + 80) }
    $after = Read-InputGuest view
    Set-InputPoint dragged $after
    if ([Math]::Abs($after.windows.thunar[0] - $before[0] - 128) -gt 5 -or
        [Math]::Abs($after.windows.thunar[1] - $before[1] - 80) -gt 5) { throw 'Thunar did not follow the drag' }

    Send-InputKeys '1d 26 a6 9d'
    Invoke-InputManager controlvm $id keyboardputstring '/home/neko/input.txt' | Out-Null
    Start-Sleep -Milliseconds 550
    Send-InputKeys '1c 9c'
    $editor = Wait-InputGuest editor {param($p) $p.active -eq 'mousepad'} 35
    Set-InputPoint editor $editor
    $x = $editor.windows.mousepad[0] + 172
    $y = $editor.windows.mousepad[1] + 184
    Select-InputText $x $y '10 90'
    Set-InputPoint first (Wait-InputGuest first {param($p) $p.marks.q -gt 0})
    foreach ($i in 1..6) { Send-InputMouse $x $y 0 1 }
    Start-Sleep -Milliseconds 650
    Select-InputText $x $y '11 91'
    Set-InputPoint second (Wait-InputGuest second {param($p) $p.marks.w -gt $p.marks.q})
    Send-InputKeys '1d e0 4f e0 cf 9d 1c 9c'
    Invoke-InputManager controlvm $id keyboardputstring 'neko' | Out-Null
    Send-InputKeys '39 b9 38 2a aa b8'
    Invoke-InputManager controlvm $id keyboardputstring 'ghbdtn' | Out-Null
    Send-InputKeys '1d 1f 9f 9d'
    $saved = Wait-InputGuest saved {param($p) $p.mixed}
    Set-InputPoint saved $saved
    Save-InputScreen saved
    Send-InputKeys '38 2a aa b8'
    Send-InputKeys '38 0f 8f b8'
    Set-InputPoint thunar (Wait-InputGuest view {param($p) $p.active -eq 'thunar'})
    Send-InputKeys '38 0f 8f b8'
    Set-InputPoint returned (Wait-InputGuest view {param($p) $p.active -eq 'mousepad'})
    $small = Set-InputDisplay 800 600
    Set-InputPoint small $small
    foreach ($kind in @('thunar', 'mousepad')) {
        $r = $small.windows.$kind
        if (!$r -or $r[0] -lt 0 -or $r[1] -lt 0 -or $r[0]+$r[2] -gt 800 -or $r[1]+$r[3] -gt 600) {
            throw "$kind was clipped after shrinking the desktop"
        }
    }
    Save-InputScreen small
    Set-InputPoint expanded (Set-InputDisplay 1280 800)
    $final = Read-InputGuest saved
    if ($final.sha256 -ne $saved.sha256) { throw 'Saved input changed during resizing' }
}

function Start-InputApplication([ValidateSet('neko-graphics','neko-live-info')][string]$Command) {
    Send-InputKeys '38 3c bc b8'
    [void](Wait-InputGuest gpu-window {param($p) $p.page -eq 'finder'})
    Invoke-InputManager controlvm $id keyboardputstring "$Command " | Out-Null
    Start-Sleep -Milliseconds 640
    if ((Read-InputGuest gpu-window).page -ne 'finder') { throw 'Application finder lost focus' }
    Send-InputKeys '1c 9c'
}

function Test-InputBuild {
    $report.phase = 'build'
    $expected = (Get-FileHash -LiteralPath (Join-Path $IsoDirectory 'build-info.json')).Hash.ToLowerInvariant()
    [void](Set-InputDisplay 800 600)
    Start-InputApplication 'neko-live-info'
    $live = Wait-InputGuest build-window {param($p) ($p.screen -join 'x') -eq '800x600'} 32
    if ($live.commit -cne $bundle.Info.git_commit -or $live.stamp -cne $expected) {
        throw 'Live window does not match the mounted bundle'
    }
    Send-InputKeys '1d 2e ae 9d'
    $copy = Wait-InputGuest build-copied {param($p) $p.copied -and $p.commit -ceq $live.commit -and $p.stamp -ceq $expected}
    Save-InputScreen build
    Send-InputKeys '01 81'
    [void](Wait-InputGuest view {param($p) $p.active -eq 'mousepad'})
    [void](Set-InputDisplay 1280 800)
    $note = Read-InputGuest saved
    if ($note.sha256 -ne $report.points.saved.sha256) { throw 'Document changed while copying the build' }
    $report.build = [ordered]@{
        window = $copy; note = $note.sha256
        screenshot = (Get-FileHash -LiteralPath (Join-Path $work 'build.png')).Hash.ToLowerInvariant()
    }
    Write-Host "NEKO_VBOX_BUILD $($copy.commit)"
}

function Test-InputSceneSeries([bool]$GpuProfile, [string]$Prefix, $Scenes) {
    $modes = if ($gpuProfile) { 'opengl64','vulkan64','opengl32','vulkan32' } else { 'opengl64' }
    foreach ($mode in $modes) {
        $scene = Wait-InputGuest gpu-frame {
            param($p) $p.colors -eq 5 -and "$($p.api)$($p.bits)" -ceq $mode
        } 40
        $file = if ($gpuProfile) { "frame-$Prefix$mode" } else { 'frame' }
        Save-InputScreen $file
        $scenes[$mode] = [ordered]@{
            scene = $scene
            sha256 = (Get-FileHash -LiteralPath (Join-Path $work "$file.png")).Hash.ToLowerInvariant()
        }
        if ($scene.api -eq 'opengl') {
            $x = [int]$scene.window[0] + 145
            $y = [int]$scene.window[1] + 168
            if ($x -lt 0 -or $x -ge 800 -or $y -lt 0 -or $y -ge 600) { throw 'Scene outside the guest display' }
            Send-InputMouse $x $y
            try { Send-InputMouse $x $y 1 } finally { Send-InputMouse $x $y }
            Send-InputMouse 8 80
        } else {
            Send-InputKeys '39 b9'
        }
        Write-Host "NEKO_VBOX_FRAME_VISIBLE $Prefix$mode"
    }
}

function Test-InputWindowGpu {
    $report.phase = 'window-gpu'
    Send-InputKeys '1d 04 84 9d'
    [void](Wait-InputGuest gpu-window {param($p) $p.page -eq 'frames'})
    Send-InputKeys '1d 25 a5 9d'
    [void](Wait-InputGuest gpu-window {param($p) $p.page -eq 'observer' -and ($p.screen -join 'x') -eq '800x600'})
    Send-InputKeys '1d 1c 9c 9d'
    $watch = [Diagnostics.Stopwatch]::StartNew()
    Send-InputKeys '38 0f 8f b8'
    Start-Sleep -Milliseconds 360
    if ((Read-InputGuest view).active -ne 'mousepad') {
        # Xfwm may put the parent of the transient window first.
        if ((Read-InputGuest gpu-window).page -ne 'frames') { throw 'Unexpected first task on Alt+Tab' }
        Send-InputKeys '38 0f 8f 0f 8f b8'
    }
    [void](Wait-InputGuest view {param($p) $p.active -eq 'mousepad'} 4)
    if ($watch.ElapsedMilliseconds -gt 4400) { throw 'Missed the activation interval' }
    # Move the caret in the known document without saving or changing its text.
    while ($watch.ElapsedMilliseconds -lt 8700) {
        Send-InputKeys 'e0 48 e0 c8'
        Send-InputKeys 'e0 50 e0 d0'
    }
    $editor = Read-InputGuest gpu-editor
    Send-InputKeys '38 0f 8f b8'
    $page = Wait-InputGuest gpu-window {param($p) $p.page -in @('frames','observer')}
    if ($page.page -eq 'frames') { Send-InputKeys '1d 25 a5 9d' }
    $dialog = Wait-InputGuest gpu-window {param($p) $p.page -eq 'observer'}
    Send-InputMouse 8 80
    Save-InputScreen window-gpu
    Send-InputKeys '2a 0f 8f aa'
    Send-InputKeys '1d 1e 9e 9d'
    Send-InputKeys '1d 2e ae 9d'
    $summary = Read-InputGuest gpu-observer
    Send-InputKeys '01 81'
    [void](Wait-InputGuest gpu-window {param($p) $p.page -eq 'frames'})
    $note = Read-InputGuest saved
    if ($note.sha256 -ne $report.points.saved.sha256 -or $editor.physical -ne $false -or
        $summary.physical -ne $false -or $summary.signal -notin @('updates','present')) {
        throw 'Unexpected editor activity or change to the test document'
    }
    $report.windowProbe = [ordered]@{
        window = $dialog; editor = $editor; summary = $summary; note = $note.sha256
        screenshot = (Get-FileHash -LiteralPath (Join-Path $work 'window-gpu.png')).Hash.ToLowerInvariant()
    }
    Write-Host "NEKO_VBOX_WINDOW_GPU mousepad $($summary.signal) physical=unconfirmed"
}

function Test-InputFrames {
    $report.phase = 'frames'
    Send-InputKeys '1d 04 84 9d'
    [void](Wait-InputGuest gpu-window {param($p) $p.page -eq 'frames' -and ($p.screen -join 'x') -eq '800x600'})
    Send-InputKeys '1d 1c 9c 9d'
    $gpuProfile = $bundle.Info.profile -ceq 'live-gpu'
    $scenes = [ordered]@{}
    Test-InputSceneSeries $gpuProfile '' $scenes
    $table = Wait-InputGuest gpu-window {param($p) $p.page -eq 'results' -and ($p.screen -join 'x') -eq '800x600'} 40
    Send-InputMouse 8 80
    if ($gpuProfile) {
        Save-InputScreen frame-results
        Send-InputKeys '1d 2a 1c 9c aa 9d'
        $pair = Wait-InputGuest gpu-window {param($p) $p.page -eq 'comparison' -and ($p.screen -join 'x') -eq '800x600'}
        Send-InputKeys '1d 2a 2e ae aa 9d'
        $data = Wait-InputGuest gpu-comparison {param($p) $p.auto.cases.Count -eq 4}
        Save-InputScreen frame-comparison
        if ($AfterPrime) {
            $initial = $data
            $returnScenes = [ordered]@{}
            Send-InputKeys '1d 1c 9c 9d'
            Test-InputSceneSeries $true 'return-' $returnScenes
            $after = Wait-InputGuest gpu-window {
                param($p) $p.page -eq 'comparison' -and ($p.screen -join 'x') -eq '800x600'
            } 40
            Send-InputMouse 8 80
            Send-InputKeys '1d 2a 2e ae aa 9d'
            $data = Wait-InputGuest gpu-comparison {param($p) $p.'return'.cases.Count -eq 4}
            foreach ($key in 'auto','nvidia-prime') {
                if (($initial.$key | ConvertTo-Json -Compress -Depth 10) -cne
                    ($data.$key | ConvertTo-Json -Compress -Depth 10)) { throw "Original run changed ($key)" }
            }
            Save-InputScreen frame-return
            $report.afterPrime = [ordered]@{
                scenes = $returnScenes; table = $after
                screenshot = (Get-FileHash -LiteralPath (Join-Path $work 'frame-return.png')).Hash.ToLowerInvariant()
            }
            Write-Host 'NEKO_VBOX_FRAME_RETURN software=4 retained=2'
        }
        Send-InputKeys '1d 1f 9f 9d'
        $dialog = Wait-InputGuest gpu-window {
            param($p) $p.page -eq 'save' -and ($p.screen -join 'x') -eq '800x600' -and $p.button.Count -eq 2
        }
        Save-InputScreen frame-save
        $x = [int]$dialog.button[0]
        $y = [int]$dialog.button[1]
        if ($x -lt 0 -or $x -ge 800 -or $y -lt 0 -or $y -ge 600) { throw 'Save outside guest display' }
        Send-InputMouse $x $y
        $pointer = (Read-InputGuest view).pointer
        $report.saveTarget = [ordered]@{ dialog = $dialog; target = @($x,$y); pointer = $pointer }
        Write-Host "NEKO_VBOX_SAVE_TARGET $($dialog.window) $x $y pointer $pointer"
        if ([math]::Abs($pointer[0] - $x) -gt 3 -or [math]::Abs($pointer[1] - $y) -gt 3) {
            throw 'Absolute pointer missed Save after display resize'
        }
        try { Send-InputMouse $x $y 1 } finally { Send-InputMouse $x $y }
        $export = Wait-InputGuest gpu-saved {param($p) $p.build.commit -ceq $bundle.Info.git_commit} 30
        $report.comparison = [ordered]@{
            scenes = $scenes; table = $table; comparison = $pair; runs = $data
            dialog = $dialog; export = $export
            save = (Get-FileHash -LiteralPath (Join-Path $work 'frame-save.png')).Hash.ToLowerInvariant()
            results = (Get-FileHash -LiteralPath (Join-Path $work 'frame-results.png')).Hash.ToLowerInvariant()
            screenshot = (Get-FileHash -LiteralPath (Join-Path $work 'frame-comparison.png')).Hash.ToLowerInvariant()
        }
        Write-Host 'NEKO_VBOX_FRAME_COMPARISON software=4 prime=refused'
        return
    }
    Send-InputKeys '1d 2a 2e ae aa 9d'
    $result = Wait-InputGuest gpu-copied {param($p) $p.cases.Count -eq 4}
    Save-InputScreen frame-results
    $report.frames = [ordered]@{
        scene = $scene; table = $table; result = $result
        screenshot = $scenes.opengl64.sha256
        results = (Get-FileHash -LiteralPath (Join-Path $work 'frame-results.png')).Hash.ToLowerInvariant()
    }
    Write-Host "NEKO_VBOX_FRAME $($result.cases[0].input) $($result.cases[0].mode) $($result.cases[0].frame_ns.Count)"
}

function Test-InputVideo {
    $report.phase = 'video'
    $quiet = Read-InputGuest video-quiet
    if (!$quiet.muted) { throw 'Expected a muted guest output' }
    $driver = if ($AudioController -eq 'ac97') { 'snd_intel8x0' } else { 'snd_hda_intel' }
    if ($quiet.driver -ne $driver) { throw "Unexpected guest audio driver $($quiet.driver)" }
    Send-InputKeys '1d 05 85 9d'
    $page = Wait-InputGuest gpu-window {param($p) $p.page -eq 'video' -and ($p.screen -join 'x') -eq '800x600'}
    Save-InputScreen video
    Send-InputMouse 8 80
    Send-InputKeys '1d 1c 9c 9d'
    $start = Wait-InputGuest video-playing {param($p) $p.colors -eq 5} 90
    Write-Host ('NEKO_VBOX_PLAYBACK ' + ($start | ConvertTo-Json -Compress -Depth 6))
    $report.video_probe = [ordered]@{ quiet = $quiet; first = $start }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    try {
        $movie = Wait-InputGuest video-playing {param($p) $p.frame -ge 24 -and $p.frame -gt $start.frame} 12
    } catch {
        $report.video_probe.elapsed_ms = $clock.ElapsedMilliseconds
        $report.video_probe.last = Read-InputGuest video-playing
        throw
    }
    Write-Host "NEKO_VBOX_STARTED_VIDEO $($start.frame) $($movie.frame) $($movie.sinks)"
    Send-InputKeys '39 b9'
    $paused = Read-InputGuest video-playing
    Save-InputScreen video-paused
    Send-InputKeys '21 a1'
    $full = Wait-InputGuest video-playing {param($p) ($p.window -join ',') -eq '0,0,800,600'} 20
    Write-Host "NEKO_VBOX_PAUSED $($paused.frame) $($full.frame) $($full.sinks)"
    if ($paused.frame -ne $full.frame -or $full.frame -lt $movie.frame) { throw 'Pause did not hold the frame' }
    Save-InputScreen video-fullscreen
    Send-InputKeys '39 b9'
    $resumed = Wait-InputGuest video-playing {param($p) $p.frame -gt $full.frame + 5} 14
    Write-Host "NEKO_VBOX_RESUMED $($resumed.frame) $($resumed.sinks)"
    $active = @($resumed.pointers.PSObject.Properties | Where-Object { $_.Value.hw_ptr -gt 0 })
    if ($active.Count -ne 1 -or $resumed.sinks -notcontains 'RUNNING') { throw 'No advancing ALSA playback' }
    $end = Wait-InputGuest gpu-window {param($p) $p.page -eq 'video-results' -and ($p.screen -join 'x') -eq '800x600'} 45
    Send-InputKeys '1d 2a 2e ae aa 9d'
    $data = Wait-InputGuest video-copied {param($p) $p.status -eq 'played'}
    Save-InputScreen video-result
    $shots = [ordered]@{}
    foreach ($label in 'video','video-paused','video-fullscreen','video-result') {
        $shots[$label] = (Get-FileHash -LiteralPath (Join-Path $work "$label.png")).Hash.ToLowerInvariant()
    }
    $report.video = [ordered]@{
        page = $page; start = $start; window = $movie; paused = $paused; full = $full
        resumed = $resumed; summary = $end; playback = $data
        shots = $shots; host_audio = 'default'; guest_audio = $quiet
    }
    Write-Host "NEKO_VBOX_VIDEO $($data.profile) $($data.player.vo) $($data.player.ao) $($data.player.movie_ms)"
}

function Test-InputGraphics {
    $report.phase = 'graphics'
    $gpu = Read-InputGuest gpu
    Write-Host "NEKO_VBOX_GRAPHICS $($gpu.pci) $($gpu.driver) $($gpu.renderer)"
    Start-InputApplication 'neko-graphics'
    $large = Wait-InputGuest gpu-window {param($p) $p.page -eq 'overview' -and ($p.screen -join 'x') -eq '1280x800'} 32
    Save-InputScreen graphics
    [void](Set-InputDisplay 800 600)
    $small = Wait-InputGuest gpu-window {param($p) $p.page -eq 'overview' -and ($p.screen -join 'x') -eq '800x600'}
    Save-InputScreen graphics-small
    Send-InputKeys '1d 03 83 9d'
    $drivers = Wait-InputGuest gpu-window {param($p) $p.page -eq 'drivers'}
    Save-InputScreen graphics-drivers
    if ($WindowGpu) { Test-InputWindowGpu }
    if ($Frames) { Test-InputFrames }
    if ($Video) { Test-InputVideo }
    Send-InputKeys '01 81'
    [void](Wait-InputGuest view {param($p) $p.active -eq 'mousepad'})
    [void](Set-InputDisplay 1280 800)
    $note = Read-InputGuest saved
    if ($note.sha256 -ne $report.points.saved.sha256) { throw 'Document changed during graphics checks' }
    if (($gpu | ConvertTo-Json -Compress) -cne ((Read-InputGuest gpu) | ConvertTo-Json -Compress)) {
        throw 'Virtual display changed during graphics checks'
    }
    $report.graphics = [ordered]@{
        adapter = $gpu; overview = $large; small = $small; drivers = $drivers; note = $note.sha256
        screenshot = (Get-FileHash -LiteralPath (Join-Path $work 'graphics-small.png')).Hash.ToLowerInvariant()
    }
}

function Get-InputMachine {
    $config = @(Invoke-InputManager showvminfo $id --machinereadable)
    $expected = (Join-Path $work "$name\$name.vbox").Replace('\', '\\')
    if ($config -notcontains "name=""$name""" -or $config -notcontains "CfgFile=""$expected""" -or
        $config -notcontains "UUID=""$id""") { throw 'Refusing to operate on an unrelated VM' }
    return $config
}

function Stop-InputMachine {
    $config = Get-InputMachine
    if ($config -contains 'VMState="running"') {
        try {
            Invoke-InputManager controlvm $id shutdown | Out-Null
        } catch { Invoke-InputManager controlvm $id acpipowerbutton | Out-Null }
        $until = [DateTime]::UtcNow.AddSeconds(50)
        do {
            Start-Sleep -Seconds 2
            $config = Get-InputMachine
        } while ($config -notcontains 'VMState="poweroff"' -and [DateTime]::UtcNow -lt $until)
    }
    # Never discard a saved session, use --delete, or force-stop a running VM.
    if ($config -notcontains 'VMState="poweroff"') { throw "Check the disposable VM $name in VirtualBox" }
    Invoke-InputManager unregistervm $id | Out-Null
}

if (Test-Path -LiteralPath $work) { throw 'Test directory already exists' }
[void][IO.Directory]::CreateDirectory($work)
Write-Host "NEKO_VBOX_DIRECTORY $work"
$report.virtualbox = Invoke-InputManager --version
try {
    Invoke-InputManager createvm --name $name --ostype ArchLinux_64 --basefolder $work --register | Out-Null
    $row = Invoke-InputManager showvminfo $name --machinereadable | Where-Object { $_ -match '^UUID=' }
    if ($row -notmatch '^UUID="([a-f0-9-]{36})"$') { throw 'Missing test VM identity' }
    $id = $Matches[1]
    [void](Get-InputMachine)
    $options = Get-NekoLiveSettings -Offline -AudioController $AudioController
    Invoke-InputManager modifyvm $id @options | Out-Null
    # Optional serial output only for this new diskless test. Never enable
    # the UART, a named pipe or a host serial port on the user's own VM.
    $report.serial_diagnostics = [bool]$SerialDiagnostics
    if ($SerialDiagnostics) {
        $serial = Join-Path $work 'serial.log'
        if (Test-Path -LiteralPath $serial) { throw 'Diagnostic log already exists' }
        Invoke-InputManager modifyvm $id --uart1 0x3F8 4 --uart-mode1 file $serial | Out-Null
    }
    Invoke-InputManager storagectl $id --name NekoLive --add sata --controller IntelAhci --portcount 1 --bootable on | Out-Null
    Invoke-InputManager storageattach $id --storagectl NekoLive --port 0 --device 0 --type dvddrive --medium $bundle.Path | Out-Null
    $config = Get-InputMachine
    [xml]$definition = Get-Content -LiteralPath (Join-Path $work "$name\$name.vbox") -Raw -Encoding utf8
    $drives = $definition.SelectNodes("//*[local-name()='StorageController']/*[local-name()='AttachedDevice']")
    if ($Video -and ($config -notcontains 'audio="default"' -or $config -notcontains 'audio_out="on"')) {
        throw 'Expected the default Preview audio driver and virtual playback'
    }
    if ($drives.Count -ne 1 -or $drives[0].GetAttribute('type') -ne 'DVD' -or
        $definition.SelectNodes("//*[local-name()='SharedFolder']").Count -or
        $config -notcontains 'clipboard="disabled"' -or $config -notcontains 'draganddrop="disabled"' -or
        $config -notcontains 'cableconnected1="off"' -or $config -notcontains 'audio_in="off"' -or
        $config -notcontains ('"NekoLive-0-0"="' + $bundle.Path.Replace('\', '\\') + '"')) {
        throw 'Expected an offline Live VM with exactly the specified DVD'
    }
    $report.profile = $options
    $watch = [Diagnostics.Stopwatch]::StartNew()
    Invoke-InputManager startvm $id --type headless | Out-Null
    $started = $true
    $report.phase = 'boot'
    Write-Host "NEKO_VBOX_STARTED $id"
    $reason = 'Guest Additions not ready'
    $copied = $false
    do {
        Start-Sleep -Seconds 2
        try {
            $additions = Invoke-InputManager guestproperty get $id '/VirtualBox/GuestAdd/Version'
            if ($additions -notmatch '^Value: ([0-9.]+)$') { continue }
            if (!$report.guest_additions) {
                $report.guest_additions = $Matches[1]
                $report.additions_ms = $watch.ElapsedMilliseconds
                Write-Host "NEKO_VBOX_ADDITIONS $($report.guest_additions)"
            }
            if (!$copied) {
                Invoke-InputManager guestcontrol $id copyto @account $source $guestFile | Out-Null
                $copied = $true
                $report.phase = 'desktop'
                Write-Host 'NEKO_VBOX_OBSERVER_READY'
            }
            $desktop = Read-InputGuest ready
            break
        } catch { $reason = $_.Exception.Message }
    } while ($watch.Elapsed.TotalSeconds -lt $BootTimeout)
    if (!$desktop) {
        # A failed cleanup must not hide the original error.
        Write-Warning "Live desktop did not start. $reason"
        throw "Live desktop did not start. $reason"
    }
    $report.phase = 'input'
    Write-Host 'NEKO_VBOX_DESKTOP'
    $report.ready_ms = $watch.ElapsedMilliseconds
    Set-InputPoint ready $desktop
    $vbox = New-Object -ComObject 'VirtualBox.VirtualBox'
    $session = New-Object -ComObject 'VirtualBox.Session'
    $machine = $vbox.FindMachine($id)
    # LockType_Shared connects to the already running headless session.
    $machine.LockMachine($session, 1)
    try {
        if (!$session.Console.Mouse.AbsoluteSupported) { throw 'VirtualBox did not expose an absolute tablet' }
        Test-InputTrace
        if ($Graphics -or $Frames -or $WindowGpu -or $Video) { Test-InputGraphics }
        if ($BuildInfo) { Test-InputBuild }
    } finally { $session.UnlockMachine() }
    if ($Network) {
        $report.phase = 'network'
        Invoke-InputManager controlvm $id setlinkstate1 on | Out-Null
        $until = [DateTime]::UtcNow.AddSeconds(55)
        $report.network = 'failed'
        do {
            Start-Sleep -Seconds 2
            try {
                $reply = Invoke-InputGuest '/usr/bin/curl' @('-fsS', '--max-time', '8', '-o', '/dev/null',
                    '-w', '%{http_code}', 'https://archlinux.org/')
                if ($reply -eq '200') { $report.network = 'offline-then-nat-https-200'; break }
            } catch { $reason = $_.Exception.Message }
        } while ([DateTime]::UtcNow -lt $until)
        if ($report.network -eq 'failed') { throw "NAT did not recover. $reason" }
    }
    $report.result = 'passed'
    $report.phase = 'done'
} catch {
    if ($started) { try { Save-InputScreen failed } catch { Write-Warning 'No failure screenshot' } }
    throw
} finally {
    try {
        if ($session) { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($session) }
        if ($vbox) { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($vbox) }
        if ($id) { Stop-InputMachine; $report.unregistered = $true }
    } finally {
        if (!$report.unregistered) { $report.result = 'incomplete' }
        $report | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $work 'input.json') -Encoding utf8
    }
}
Write-Host 'NEKO_VBOX_INPUT_PASSED'
