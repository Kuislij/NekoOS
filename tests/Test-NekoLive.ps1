# Run in Windows PowerShell or pwsh. Does not require or run VirtualBox.
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts/NekoLive.psm1') -Force
$testRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$tag = 'neko-live-' + [Guid]::NewGuid().ToString('N')
$folder = Join-Path $testRoot $tag
$files = [ordered]@{
    'nekoos-live-x86_64.iso' = 'synthetic image'
    'packages.lock' = 'virtualbox-guest-utils 7.2.0-1'
    'build-info.json' = '{"format":1,"live_persistence":false}'
    'archiso-version.txt' = '90-1'
    'boot-modes.txt' = 'BIOS UEFI'
}
function Write-NekoSample {
    $rows = foreach ($key in $files.Keys) {
        $path = Join-Path $folder $key
        [IO.File]::WriteAllText($path, $files[$key], [Text.Encoding]::ASCII)
        $sha = (Get-FileHash -LiteralPath $path).Hash.ToLowerInvariant()
        $sha + '  ' + $key
    }
    Set-Content -LiteralPath (Join-Path $folder 'SHA256SUMS') -Encoding Ascii -Value $rows
}
function Assert-NekoRefused([string]$Expected) {
    try { $null = Get-NekoLiveBundle $folder }
    catch {
        if ($_.Exception.Message -like "$Expected*") { return }
        throw
    }
    throw "Invalid bundle accepted ($Expected)"
}
function Assert-NekoPreviewRefused([string]$Expected) {
    try { $null = Get-NekoPreviewImage $folder }
    catch {
        if ($_.Exception.Message -like "$Expected*") { return }
        throw
    }
    throw "Invalid Preview accepted ($Expected)"
}
function Assert-NekoOptions([string[]]$Values, [string]$Cable, [string]$Audio = 'ac97') {
    if ($Values.Count % 2 -ne 0) { throw 'Broken option pairs' }
    $options = @{}
    for ($i = 0; $i -lt $Values.Count; $i += 2) {
        $options.Add($Values[$i], $Values[$i+1])
    }
    $expected = @{
        '--mouse' = 'usbtablet'; '--keyboard' = 'ps2'; '--graphicscontroller' = 'vmsvga'
        '--nic1' = 'nat'; '--cable-connected1' = $Cable; '--nat-localhostreachable1' = 'off'
        '--clipboard-mode' = 'disabled'; '--drag-and-drop' = 'disabled'
        '--audio-in' = 'off'; '--boot1' = 'dvd'; '--boot2' = 'none'
        '--audio-enabled' = 'on'; '--audio-out' = 'on'; '--audio-controller' = $Audio
    }
    foreach ($key in $expected.Keys) {
        if ($options[$key] -cne $expected[$key]) { throw "Unexpected value of $key" }
    }
}

$created = New-Item -ItemType Directory -Path $folder
try {
    Assert-NekoOptions (Get-NekoLiveSettings) 'on'
    Assert-NekoOptions (Get-NekoLiveSettings -Offline) 'off'
    Assert-NekoOptions (Get-NekoLiveSettings -AudioController hda) 'on' 'hda'
    Assert-NekoOptions (Get-NekoLiveSettings -AudioController AC97 -Offline) 'off'
    try { $null = Get-NekoLiveSettings -AudioController unknown; throw 'Unexpected controller accepted' }
    catch [System.Management.Automation.ParameterBindingException] { }
    Write-NekoSample
    $bundle = Get-NekoLiveBundle $folder
    if ($bundle.Sha256 -ne (Get-FileHash -LiteralPath $bundle.Path).Hash) { throw 'Wrong ISO digest' }
    Assert-NekoPreviewRefused 'Preview requires a clean build'
    $files['build-info.json'] = '{"format":1,"live_persistence":false,"source_dirty":true,"git_commit":"' + ('a' * 40) + '"}'
    Write-NekoSample
    Assert-NekoPreviewRefused 'Preview requires a clean build'
    $files['build-info.json'] = $files['build-info.json'].Replace('true', 'false')
    Write-NekoSample
    if ((Get-NekoPreviewImage $folder) -cne $bundle.Path) { throw 'Preview must reuse the ISO in place.' }
    $regular = Get-NekoPreviewImage $folder -PassThru
    if ((Get-NekoLiveTarget $regular).Name -cne 'NekoOS Live' -or
        (Get-NekoLiveTarget $regular -Preview).Name -cne 'NekoOS Preview') { throw 'Legacy Live target changed.' }
    $clean = $files['build-info.json']
    $files['build-info.json'] = $clean.Replace('"format":1', '"format":1,"profile":"live-gpu"')
    Write-NekoSample
    $gpu = Get-NekoPreviewImage $folder -PassThru
    $target = Get-NekoLiveTarget $gpu -Preview
    if ($target.Name -cne 'NekoOS Live GPU' -or $target.Marker -cne 'NekoOS/LiveGPU' -or
        $gpu.Path -cne $bundle.Path) { throw 'GPU Preview must have an independent machine and use its own DVD.' }
    try { $null = Get-NekoLiveTarget $gpu; throw 'GPU allowed to replace Live' }
    catch { if ($_.Exception.Message -notlike 'Use -Preview*') { throw } }
    $files['build-info.json'] = $files['build-info.json'].Replace('live-gpu', 'not-a-profile')
    Write-NekoSample
    Assert-NekoPreviewRefused 'Unknown Live ISO profile'
    $files['build-info.json'] = $clean
    Write-NekoSample
    Add-Content -LiteralPath $bundle.Path -Value 'changed' -Encoding Ascii
    Assert-NekoPreviewRefused 'Preview ISO checksum mismatch'
    Write-NekoSample
    $manifest = Join-Path $folder 'SHA256SUMS'
    $lines = @(Get-Content -LiteralPath $manifest)
    Set-Content -LiteralPath $manifest -Encoding Ascii -Value $lines[0..3]
    Assert-NekoRefused 'Unexpected Live ISO manifest'
    Set-Content -LiteralPath $manifest -Encoding Ascii -Value ($lines[0..3] + $lines[1])
    Assert-NekoRefused 'Invalid or duplicate'
    Set-Content -LiteralPath $manifest -Encoding Ascii -Value $lines
    Add-Content -LiteralPath (Join-Path $folder 'packages.lock') -Value 'changed' -Encoding Ascii
    Assert-NekoRefused 'Checksum mismatch'
    $files['build-info.json'] = '{"format":1,"live_persistence":true}'
    Write-NekoSample
    Assert-NekoRefused 'Expected an ephemeral'
    $files['build-info.json'] = '{"format":1,"live_persistence":false}'
    $files['packages.lock'] = 'linux 1-1'
    Write-NekoSample
    Assert-NekoRefused 'Rebuild the Live ISO'
    Write-Output 'NEKO_LIVE_SETTINGS_PASSED'
} finally {
    # Delete just the fixed test files, with no recursive directory operations.
    if ($created.FullName -ne [IO.Path]::GetFullPath($folder) -or $created.Name -cne $tag) {
        throw 'Unexpected test folder'
    }
    foreach ($file in (@($files.Keys) + 'SHA256SUMS')) {
        $path = Join-Path $created.FullName $file
        if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path }
    }
    [IO.Directory]::Delete($created.FullName, $false)
}
