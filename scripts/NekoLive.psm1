# The download path and VirtualBox both check the manifest and its sidecars.
# Callers stream and hash the ISO separately to avoid reading it twice.
function Get-NekoLiveContents {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$IsoDirectory)
    $isoName = 'nekoos-live-x86_64.iso'
    # Require a complete Live download from a trusted source, never an arbitrary DVD.
    $manifest = Get-Content -LiteralPath (Join-Path $IsoDirectory 'SHA256SUMS') -Encoding Ascii
    $files = @($isoName, 'packages.lock', 'build-info.json', 'archiso-version.txt', 'boot-modes.txt')
    if ($manifest.Count -ne $files.Count) { throw 'Unexpected Live ISO manifest.' }
    $hashes = @{}
    foreach ($line in $manifest) {
        if ($line -cnotmatch '^([a-f0-9]{64})  ([a-z][a-z0-9._-]*)$' -or
            $files -cnotcontains $Matches[2] -or $hashes.ContainsKey($Matches[2])) {
            throw 'Invalid or duplicate Live ISO manifest entry.'
        }
        $hashes[$Matches[2]] = $Matches[1]
    }
    foreach ($file in $files[1..4]) {
        if ((Get-FileHash -LiteralPath (Join-Path $IsoDirectory $file)).Hash -ne $hashes[$file]) {
            throw "Checksum mismatch for $file."
        }
    }
    $info = Get-Content -LiteralPath (Join-Path $IsoDirectory 'build-info.json') -Raw | ConvertFrom-Json
    if ($info.format -ne 1 -or $info.live_persistence -isnot [bool] -or $info.live_persistence) {
        throw 'Expected an ephemeral NekoOS Live ISO.'
    }
    if ($info.PSObject.Properties['profile'] -and
        ($info.profile -isnot [string] -or $info.profile -cnotin @('live', 'live-gpu'))) {
        throw 'Unknown Live ISO profile.'
    }
    return [PSCustomObject]@{
        Path = Join-Path $IsoDirectory $isoName
        Sha256 = $hashes[$isoName]
        Info = $info
    }
}

function Get-NekoLiveBundle {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$IsoDirectory)
    $bundle = Get-NekoLiveContents -IsoDirectory $IsoDirectory
    if (!(Select-String -LiteralPath (Join-Path $IsoDirectory 'packages.lock') -Pattern '^virtualbox-guest-utils\s')) {
        throw 'Rebuild the Live ISO with virtualbox-guest-utils before setting up VirtualBox.'
    }
    return $bundle
}

function Get-NekoPreviewImage {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$IsoDirectory, [switch]$PassThru)
    $folder = Get-Item -LiteralPath $IsoDirectory
    if (!$folder.PSIsContainer -or $folder.FullName.StartsWith('\\') -or
        ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Use an unpacked local Preview folder.'
    }
    if ($env:OS -eq 'Windows_NT' -and [IO.DriveInfo]::new($folder.Root.FullName).DriveType -ne 'Fixed') {
        throw 'Keep the Preview ISO on a local fixed drive.'
    }
    foreach ($item in (Get-ChildItem -LiteralPath $folder.FullName -Force)) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Unexpected link in the Preview folder.'
        }
    }
    $bundle = Get-NekoLiveBundle -IsoDirectory $folder.FullName
    if ($bundle.Info.source_dirty -isnot [bool] -or $bundle.Info.source_dirty -or
        $bundle.Info.git_commit -cnotmatch '^[0-9a-f]{40}$') {
        throw 'Preview requires a clean build with a source commit.'
    }
    if ((Get-FileHash -LiteralPath $bundle.Path -Algorithm SHA256).Hash -ne $bundle.Sha256) {
        throw 'Preview ISO checksum mismatch.'
    }
    if ($PassThru) { return $bundle }
    return $bundle.Path
}

function Get-NekoLiveTarget {
    [CmdletBinding()]
    param([Parameter(Mandatory)]$Bundle, [switch]$Preview)
    if ($Bundle.Info.profile -ceq 'live-gpu') {
        if (!$Preview) { throw 'Use -Preview for the separate Live GPU machine.' }
        return [PSCustomObject]@{ Name = 'NekoOS Live GPU'; Marker = 'NekoOS/LiveGPU' }
    }
    if ($Preview) { return [PSCustomObject]@{ Name = 'NekoOS Preview'; Marker = 'NekoOS/Preview' } }
    return [PSCustomObject]@{ Name = 'NekoOS Live'; Marker = 'NekoOS/Live' }
}

function Get-NekoLiveSettings {
    [CmdletBinding()]
    param([switch]$Offline, [ValidateSet('ac97','hda')][string]$AudioController = 'ac97')
    $cable = if ($Offline) { 'off' } else { 'on' }
    $settings = @(
        '--memory', '4096', '--cpus', '2', '--ioapic', 'on', '--vram', '128',
        '--graphicscontroller', 'vmsvga', '--accelerate-3d', 'off',
        '--boot1', 'dvd', '--boot2', 'none', '--boot3', 'none', '--boot4', 'none',
        '--firmware', 'bios', '--rtc-use-utc', 'on', '--usb-ohci', 'on',
        '--mouse', 'usbtablet', '--keyboard', 'ps2', '--nic1', 'nat',
        '--nic-type1', '82540EM', '--cable-connected1', $cable, '--nat-localhostreachable1', 'off',
        '--clipboard-mode', 'disabled', '--drag-and-drop', 'disabled',
        '--audio-enabled', 'on', '--audio-in', 'off', '--audio-out', 'on', '--audio-controller', $AudioController.ToLowerInvariant()
    )
    return $settings
}

Export-ModuleMember -Function Get-NekoLiveBundle, Get-NekoLiveSettings, Get-NekoLiveContents, Get-NekoPreviewImage, Get-NekoLiveTarget
