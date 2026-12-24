# One-time setup or ISO refresh. The desktop link runs VirtualBoxVM directly.
[CmdletBinding()]
param(
    [string]$IsoDirectory = '\\wsl.localhost\Ubuntu\home\neko\src\NekoOS\out\arch\iso',
    [string]$Storage,
    [string]$ShortcutDirectory = [Environment]::GetFolderPath('DesktopDirectory')
)
$ErrorActionPreference = 'Stop'
$name = 'NekoOS Live'
$isoName = 'nekoos-live-x86_64.iso'
$install = (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Oracle\VirtualBox').InstallDir
$manager = (Get-Item -LiteralPath (Join-Path $install 'VBoxManage.exe')).FullName
$frontend = (Get-Item -LiteralPath (Join-Path $install 'VirtualBoxVM.exe')).FullName
if (!$Storage) { $Storage = Join-Path $PSScriptRoot 'out\VirtualBox' }
$Storage = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Storage)
$IsoDirectory = (Get-Item -LiteralPath $IsoDirectory).FullName
$link = Join-Path (Get-Item -LiteralPath $ShortcutDirectory).FullName "$name.lnk"

function Invoke-NekoVBox {
    $result = & $manager @args
    if ($LASTEXITCODE -ne 0) { throw "VBoxManage $($args[0]) failed ($LASTEXITCODE)." }
    return $result
}

function Get-NekoLiveConfig([string]$Machine) {
    $current = Invoke-NekoVBox showvminfo $Machine --machinereadable
    $expectedPath = (Join-Path $vmFolder "$name.vbox").Replace('\', '\\')
    if ($current -notcontains ('CfgFile="' + $expectedPath + '"') -or
        $current -notcontains ('name="' + $name + '"')) {
        throw 'Unexpected VM name or configuration path.'
    }
    if ($current -notcontains 'VMState="poweroff"') {
        throw 'Shut down NekoOS Live from Xfce first. Running and saved VMs cannot be updated.'
    }
    return $current
}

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
if (!(Select-String -LiteralPath (Join-Path $IsoDirectory 'packages.lock') -Pattern '^virtualbox-guest-utils\s')) {
    throw 'Rebuild the Live ISO with virtualbox-guest-utils before setting up VirtualBox.'
}

$vmFolder = Join-Path $Storage $name
$registered = @(Invoke-NekoVBox list vms | Where-Object { $_ -like ('"' + $name + '" *') })
if ($registered.Count) {
    if ($registered.Count -ne 1 -or $registered[0] -notmatch '\{([a-fA-F0-9-]{36})\}$') {
        throw 'Cannot uniquely identify the existing VM.'
    }
    $id = $Matches[1]
    $config = Get-NekoLiveConfig $id
    if ((Invoke-NekoVBox getextradata $id NekoOS/Live) -ne 'Value: 1') {
        throw 'Another VM already uses this name. No changes were made.'
    }
    if ($config -match '^storagecontrollername0=' -and $config -notcontains 'storagecontrollername0="NekoLive"') {
        throw 'Unexpected storage controller. Check the VM configuration.'
    }
} elseif (Test-Path -LiteralPath $vmFolder) {
    throw "VM directory already exists. Check $vmFolder before continuing."
}

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
if ((Test-Path -LiteralPath $link) -and (!$registered.Count -or
    $shortcut.TargetPath -ne $frontend -or $shortcut.Arguments -ne "--startvm $id")) {
    throw 'The desktop shortcut belongs to another application or VM.'
}

# Use a Windows-local read-only DVD so launching does not require WSL.
[IO.Directory]::CreateDirectory($Storage) | Out-Null
$iso = Join-Path $Storage ("nekoos-live-" + $hashes[$isoName].Substring(0, 12) + '.iso')
if (Test-Path -LiteralPath $iso) {
    if ((Get-FileHash -LiteralPath $iso).Hash -ne $hashes[$isoName]) {
        throw "Existing copy has a different checksum. Check $iso."
    }
} else {
    $temporary = Join-Path $Storage ([IO.Path]::GetRandomFileName())
    try {
        [IO.File]::Copy((Join-Path $IsoDirectory $isoName), $temporary, $false)
        if ((Get-FileHash -LiteralPath $temporary).Hash -ne $hashes[$isoName]) {
            throw 'ISO checksum mismatch. The current DVD was not changed.'
        }
        [IO.File]::Move($temporary, $iso)
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
    }
}

if (!$registered.Count) {
    Invoke-NekoVBox createvm --name $name --ostype ArchLinux_64 --basefolder $Storage --register
    $idLine = Invoke-NekoVBox showvminfo $name --machinereadable | Where-Object { $_ -match '^UUID=' }
    if ($idLine -notmatch '^UUID="([a-fA-F0-9-]{36})"$') { throw 'Missing VM UUID.' }
    $id = $Matches[1]
    Invoke-NekoVBox setextradata $id NekoOS/Live 1
}
if (!$registered.Count -or $config -notcontains 'storagecontrollername0="NekoLive"') {
    $settings = @(
        '--memory', '4096', '--cpus', '2', '--ioapic', 'on', '--vram', '128',
        '--graphicscontroller', 'vmsvga', '--accelerate-3d', 'off',
        '--boot1', 'dvd', '--boot2', 'none', '--boot3', 'none', '--boot4', 'none',
        '--firmware', 'bios', '--rtc-use-utc', 'on', '--usb-ohci', 'on',
        '--mouse', 'usbtablet', '--keyboard', 'ps2', '--nic1', 'nat',
        '--nic-type1', '82540EM', '--cable-connected1', 'on', '--nat-localhostreachable1', 'off',
        '--clipboard-mode', 'disabled', '--drag-and-drop', 'disabled',
        '--audio-enabled', 'on', '--audio-in', 'off', '--audio-out', 'on', '--audio-controller', 'hda'
    )
    Invoke-NekoVBox modifyvm $id @settings
    Invoke-NekoVBox storagectl $id --name NekoLive --add sata --controller IntelAhci --portcount 1 --bootable on
}
# Copying the ISO can take a while. Never replace a custom hard disk or
# hot-swap the Live root if the shortcut was launched during the copy.
[xml]$definition = Get-Content -LiteralPath (Join-Path $vmFolder "$name.vbox") -Raw -Encoding UTF8
$drive = $definition.SelectSingleNode("//*[local-name()='StorageController' and @name='NekoLive']/*[local-name()='AttachedDevice' and @port='0' and @device='0']")
if ($drive -and $drive.GetAttribute('type') -ne 'DVD') { throw 'Expected an optical drive on port 0.' }
$current = Get-NekoLiveConfig $id
if ($current -notcontains ('"NekoLive-0-0"="' + $iso.Replace('\', '\\') + '"')) {
    Invoke-NekoVBox storageattach $id --storagectl NekoLive --port 0 --device 0 --type dvddrive --medium $iso
}
$shortcut.TargetPath = $frontend
$shortcut.Arguments = "--startvm $id"
$shortcut.WorkingDirectory = $install
$shortcut.IconLocation = "$frontend,0"
$shortcut.Description = 'NekoOS Live - Xfce (temporary session)'
$shortcut.Save()
Write-Output "Ready: $link"
Write-Output "DVD: $iso"
