# One-time setup or ISO refresh. The desktop link runs VirtualBoxVM directly.
[CmdletBinding()]
param(
    [string]$IsoDirectory = '\\wsl.localhost\Ubuntu\home\neko\src\NekoOS\out\arch\iso',
    [string]$Storage,
    [string]$ShortcutDirectory = [Environment]::GetFolderPath('DesktopDirectory'),
    [ValidateSet('ac97','hda')][string]$AudioController = 'ac97',
    [switch]$Preview
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'scripts\NekoLive.psm1') -Force
$install = (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Oracle\VirtualBox').InstallDir
$manager = (Get-Item -LiteralPath (Join-Path $install 'VBoxManage.exe')).FullName
$frontend = (Get-Item -LiteralPath (Join-Path $install 'VirtualBoxVM.exe')).FullName
if (!$Storage) { $Storage = Join-Path $PSScriptRoot 'out\VirtualBox' }
$Storage = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Storage)
$IsoDirectory = (Get-Item -LiteralPath $IsoDirectory).FullName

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
        throw "Shut down $name from Xfce first. Running and saved VMs cannot be updated."
    }
    return $current
}

if ($Preview) {
    # Keep one local copy of each Preview ISO, with independent VM names and markers.
    $bundle = Get-NekoPreviewImage -IsoDirectory $IsoDirectory -PassThru
    $iso = $bundle.Path
} else {
    $bundle = Get-NekoLiveBundle -IsoDirectory $IsoDirectory
}
$target = Get-NekoLiveTarget -Bundle $bundle -Preview:$Preview
$name = $target.Name
$marker = $target.Marker
$link = Join-Path (Get-Item -LiteralPath $ShortcutDirectory).FullName "$name.lnk"

$vmFolder = Join-Path $Storage $name
$registered = @(Invoke-NekoVBox list vms | Where-Object { $_ -like ('"' + $name + '" *') })
if ($registered.Count) {
    if ($registered.Count -ne 1 -or $registered[0] -notmatch '\{([a-fA-F0-9-]{36})\}$') {
        throw 'Cannot uniquely identify the existing VM.'
    }
    $id = $Matches[1]
    $config = Get-NekoLiveConfig $id
    if ((Invoke-NekoVBox getextradata $id $marker) -ne 'Value: 1') {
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
if (!$Preview) {
    $iso = Join-Path $Storage ("nekoos-live-" + $bundle.Sha256.Substring(0, 12) + '.iso')
}
if (!$Preview -and (Test-Path -LiteralPath $iso)) {
    if ((Get-FileHash -LiteralPath $iso).Hash -ne $bundle.Sha256) {
        throw "Existing copy has a different checksum. Check $iso."
    }
} elseif (!$Preview) {
    $temporary = Join-Path $Storage ([IO.Path]::GetRandomFileName())
    try {
        [IO.File]::Copy($bundle.Path, $temporary, $false)
        if ((Get-FileHash -LiteralPath $temporary).Hash -ne $bundle.Sha256) {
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
    Invoke-NekoVBox setextradata $id $marker 1
}
if (!$registered.Count -or $config -notcontains 'storagecontrollername0="NekoLive"') {
    $settings = Get-NekoLiveSettings -AudioController $AudioController
    Invoke-NekoVBox modifyvm $id @settings
    Invoke-NekoVBox storagectl $id --name NekoLive --add sata --controller IntelAhci --portcount 1 --bootable on
}
# Copying the ISO can take a while. Never replace a custom hard disk or
# hot-swap the Live root if the shortcut was launched during the copy.
[xml]$definition = Get-Content -LiteralPath (Join-Path $vmFolder "$name.vbox") -Raw -Encoding UTF8
$drive = $definition.SelectSingleNode("//*[local-name()='StorageController' and @name='NekoLive']/*[local-name()='AttachedDevice' and @port='0' and @device='0']")
if ($drive -and $drive.GetAttribute('type') -ne 'DVD') { throw 'Expected an optical drive on port 0.' }
$current = Get-NekoLiveConfig $id
if ($registered.Count -and $PSBoundParameters.ContainsKey('AudioController')) {
    # Preserve the user's audio settings on ordinary ISO refreshes.
    # Never reset the machine, its host driver or its input/output permissions.
    if ($definition.SelectNodes("//*[local-name()='AttachedDevice' and @type!='DVD']").Count) {
        throw 'Only diskless NekoOS Live machines support an audio controller change.'
    }
    Invoke-NekoVBox modifyvm $id --audio-controller $AudioController.ToLowerInvariant()
    $current = Get-NekoLiveConfig $id
}
if ($current -notcontains ('"NekoLive-0-0"="' + $iso.Replace('\', '\\') + '"')) {
    Invoke-NekoVBox storageattach $id --storagectl NekoLive --port 0 --device 0 --type dvddrive --medium $iso
}
$shortcut.TargetPath = $frontend
$shortcut.Arguments = "--startvm $id"
$shortcut.WorkingDirectory = $install
$shortcut.IconLocation = "$frontend,0"
$shortcut.Description = "$name - Xfce (temporary session)"
$shortcut.Save()
Write-Output "Ready: $link"
Write-Output "DVD: $iso"
