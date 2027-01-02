# Windows PowerShell 5.1 and pwsh on Linux/Windows. Network, login and large files are optional.
[CmdletBinding()]
param([string]$LocalIsoDirectory, [string]$Scratch, [switch]$Gpu)
Set-StrictMode -Version 3.0
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$module = Import-Module (Join-Path $root 'scripts/NekoLiveDownload.psm1') -Force -PassThru
Add-Type -AssemblyName System.IO.Compression
$iso = 'nekoos-live-x86_64.iso'
$files = @($iso, 'packages.lock', 'build-info.json', 'archiso-version.txt', 'boot-modes.txt', 'SHA256SUMS')
$commit = 'f149b28a6cc289831ee46393dd84deee8e44eadd'
$utf8 = [Text.UTF8Encoding]::new($false)
$large = !!$LocalIsoDirectory
if ($large) {
    if (!$Scratch) { throw 'Supply a local scratch directory for the optional full ISO test.' }
    $source = (Get-Item -LiteralPath $LocalIsoDirectory).FullName
    $info = [IO.File]::ReadAllText((Join-Path $source 'build-info.json')) | ConvertFrom-Json
    $commit = $info.git_commit
    if ($commit -cnotmatch '^[0-9a-f]{40}$') { throw 'Missing commit.' }
}
if (!$Scratch) { $Scratch = [IO.Path]::GetTempPath() }
$base = (Get-Item -LiteralPath $Scratch).FullName
$tag = 'neko-download-' + [Guid]::NewGuid().ToString('N')
$work = Join-Path $base $tag
$target = Join-Path $work 'образы [1]'
$archive = Join-Path $work 'fixture.zip'
$edition = if ($Gpu) { 'live-gpu' } else { 'live' }
$otherEdition = if ($Gpu) { 'live' } else { 'live-gpu' }
$prefix = if ($Gpu) { 'NekoOS-Live-GPU-23-' } else { 'NekoOS-Live-23-' }
$label = $prefix + $commit.Substring(0, 12)
$published = Join-Path $target $label
$seen = 0

function Assert-DownloadCheck([bool]$Condition, [string]$Case) {
    if (!$Condition) { throw "Download check failed ($Case)" }
    $script:seen++
}

function Test-Refusal([scriptblock]$Action, [string]$Message) {
    try { $null = & $Action }
    catch {
        if ($_.Exception.Message -notmatch $Message) { throw }
        Assert-DownloadCheck ([IO.Directory]::GetFileSystemEntries($target).Count -eq 0) $Message
        return
    }
    throw "Accepted an invalid download ($Message)"
}

function New-DownloadFixture([string]$Fault = '') {
    $payload = @{}
    if (!$large) {
        $raw = [byte[]]::new(65536)
        if ($Fault -ne 'header') { [Array]::Copy([byte[]](1,67,68,48,48,49,1), 0, $raw, 32768, 7) }
        $payload[$iso] = $raw
        $meta = @{ format = 1; live_persistence = $false; secure_boot = $false; profile_sha256 = 'a' * 64
            snapshot = '2026/09/29'; archiso = '90-1'; git_commit = $commit; source_dirty = $false }
        if ($Fault -eq 'dirty') { $meta.source_dirty = $true }
        if ($Fault -eq 'commit') { $meta.git_commit = '0' * 40 }
        # No profile field is the legacy standard image format.
        if ($Gpu -and $Fault -ne 'no-profile') { $meta.profile = 'live-gpu' }
        if ($Fault -eq 'profile') { $meta.profile = $otherEdition }
        if ($Fault -eq 'array') { $meta.profile = @($edition) }
        $payload['build-info.json'] = $utf8.GetBytes(($meta | ConvertTo-Json -Compress))
        $packages = "linux 6.0-1`n"
        if ($Gpu -and $Fault -ne 'packages') {
            foreach ($package in 'nvidia-open', 'nvidia-prime', 'nvidia-utils', 'lib32-nvidia-utils',
                     'vulkan-intel', 'lib32-vulkan-intel', 'lib32-sdl3') {
                $packages += "$package 1-1`n"
            }
        }
        if ($Fault -eq 'duplicate-driver' -or (!$Gpu -and $Fault -eq 'packages')) {
            $packages += "nvidia-open 1-2`n"
        }
        $payload['packages.lock'] = $utf8.GetBytes($packages)
        $payload['archiso-version.txt'] = $utf8.GetBytes("archiso 90-1`n")
        $payload['boot-modes.txt'] = $utf8.GetBytes("bios-cd`nuefi-cd`nbios-usb`nuefi-usb`n")
        if ($Fault -eq 'oversized') { $payload['boot-modes.txt'] = [byte[]]::new(65537) }
        $hash = [Security.Cryptography.SHA256]::Create()
        try {
            $lines = foreach ($name in $files[0..4]) {
                $sum = [BitConverter]::ToString($hash.ComputeHash($payload[$name])).Replace('-', '').ToLowerInvariant()
                if ($Fault -eq 'checksum' -and $name -eq $iso) { $sum = '0' * 64 }
                $sum + '  ' + $name
            }
        } finally { $hash.Dispose() }
        $payload['SHA256SUMS'] = $utf8.GetBytes(($lines -join "`n") + "`n")
        if ($Fault -eq 'sidecar') { $payload['packages.lock'] = $utf8.GetBytes('broken') }
    }
    $stream = [IO.File]::Open($archive, 'Create', 'Write', 'None')
    try {
        $zip = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Create, $true)
        try {
            foreach ($name in $files) {
                $leaf = $name
                if ($name -eq 'packages.lock') {
                    if ($Fault -eq 'traversal') { $leaf = '../escaped' }
                    if ($Fault -eq 'duplicate') { $leaf = $iso }
                    if ($Fault -eq 'missing') { continue }
                }
                $entry = $zip.CreateEntry($leaf, [IO.Compression.CompressionLevel]::NoCompression)
                if ($Fault -eq 'link' -and $name -eq 'packages.lock') { $entry.ExternalAttributes = -1610612736 }
                $output = $entry.Open()
                try {
                    if ($large) {
                        $inputFile = [IO.File]::OpenRead((Join-Path $source $name))
                        try { $inputFile.CopyTo($output, 1MB) } finally { $inputFile.Dispose() }
                    } else { $output.Write($payload[$name], 0, $payload[$name].Length) }
                } finally { $output.Dispose() }
            }
        } finally { $zip.Dispose() }
    } finally { $stream.Dispose() }
    $data.digest = 'sha256:' + (Get-FileHash -LiteralPath $archive).Hash.ToLowerInvariant()
    $data.size_in_bytes = (Get-Item -LiteralPath $archive).Length
}

# Intercept only the API and capacity. The ZIP reader, hashes and output paths are real.
$run = @{
    head_branch = 'linux/live'; head_sha = $commit; event = 'workflow_dispatch'; conclusion = 'success'
    status = 'completed'; path = ".github/workflows/$edition-iso.yml"; id = 456; run_number = 23
    repository = @{full_name = 'Kuislij/NekoOS'; id = 123}; head_repository = @{full_name = 'Kuislij/NekoOS'}
    created_at = '2026-10-01T04:05:06Z'
}
$data = @{
    workflow_run = @{id = 456; head_sha = $commit; head_branch = $run.head_branch; repository_id = 123}
    name = "nekoos-$edition-x86_64-23"; id = 789; expired = $false
    expires_at = [DateTime]::UtcNow.AddDays(1).ToString('yyyy-MM-ddTHH:mm:ssZ')
}
$mock = @{edition = $edition; run = $run; item = $data; mode = ''; path = $archive; downloads = 0}
& $module {
    param($State)
    $script:mockApi = $State
    function script:Get-NekoLiveSpace([string]$Directory) {
        if ($script:mockApi.mode -eq 'no-space' -or
            ($script:mockApi.mode -eq 'full' -and [IO.Path]::GetFileName($Directory).StartsWith('.neko-live-'))) { return 1 }
        return [IO.DriveInfo]::new([IO.Path]::GetPathRoot($Directory)).AvailableFreeSpace
    }
    function script:Invoke-NekoLiveApi {
        param($Endpoint, $Destination, $Count, $Progress)
        $api = $script:mockApi
        $choice = $api.edition
        if ($Endpoint -ceq "actions/workflows/$choice-iso.yml/runs?branch=linux%2Flive&status=success&event=workflow_dispatch&per_page=1") {
            if ($api.mode -eq 'none') { return @{workflow_runs = @()} }
            if ($api.mode -eq 'no-login') { throw 'Нужен вход в GitHub CLI. Выполните gh auth login.' }
            return @{workflow_runs = @($api.run)}
        }
        if ($Endpoint -ceq "actions/runs/456/artifacts?name=nekoos-$choice-x86_64-23") {
            if ($api.mode -eq 'missing') { return @{total_count = 0; artifacts = @()} }
            if ($api.mode -eq 'ambiguous') { return @{total_count = 2; artifacts = @($api.item, $api.item)} }
            return @{total_count = 1; artifacts = @($api.item)}
        }
        if ($Endpoint -cne 'actions/artifacts/789/zip') { throw "Unexpected API request $Endpoint" }
        $api.downloads++
        $sourceFile = [IO.File]::OpenRead($api.path)
        try { return Copy-NekoLimitedStream $sourceFile $Destination $Count 'ZIP' $Progress -Network }
        finally { $sourceFile.Dispose() }
    }
} $mock
function Read-Offer { Get-NekoLiveOffer -Branch 'linux/live' -Gpu:$Gpu }
function Save-Fixture { Save-NekoLiveOffer -Offer (Read-Offer) -Directory $target }

if (Test-Path -LiteralPath $work) { throw 'Scratch directory exists.' }
$null = [IO.Directory]::CreateDirectory($work)
try {
    $null = [IO.Directory]::CreateDirectory($target)
    New-DownloadFixture
    if (!$large) {
        Test-Refusal { Get-NekoLiveOffer -Branch 'main&event=push' } 'название ветки'
        Test-Refusal { Get-NekoLiveOffer -Branch 'a/../b' } 'название ветки'
        foreach ($mode in 'none', 'missing') {
            $mock.mode = $mode
            Assert-DownloadCheck ((Read-Offer).State -ceq $mode) $mode
        }
        $mock.mode = 'no-login'
        Test-Refusal { Read-Offer } 'gh auth login'
        $mock.mode = 'ambiguous'
        Test-Refusal { Read-Offer } 'однозначного архива'
        $mock.mode = ''
        $data.expired = $true
        Assert-DownloadCheck ((Read-Offer).State -ceq 'expired') 'expired'
        $data.expired = $false
        $data.workflow_run.head_sha = '0' * 40
        Test-Refusal { Read-Offer } 'не относится'
        $data.workflow_run.head_sha = $commit
        $run.head_repository.full_name = 'unrelated/NekoOS'
        Test-Refusal { Read-Offer } 'источник'
        $run.head_repository.full_name = 'Kuislij/NekoOS'
        $run.path = ".github/workflows/$otherEdition-iso.yml"
        Test-Refusal { Read-Offer } 'источник'
        $run.path = ".github/workflows/$edition-iso.yml"
        $data.name = "nekoos-$otherEdition-x86_64-23"
        Test-Refusal { Read-Offer } 'не относится'
        $data.name = "nekoos-$edition-x86_64-23"
        $changed = Read-Offer
        $changed.Profile = 'other'
        Test-Refusal { Save-NekoLiveOffer -Directory $target -Offer $changed } 'Неизвестный профиль'
        $before = Read-Offer
        $data.id++
        Test-Refusal { Save-NekoLiveOffer -Directory $target -Offer $before } 'изменилась'
        $data.id--
        $mock.mode = 'no-space'
        Test-Refusal { Save-Fixture } 'Недостаточно места'
        Assert-DownloadCheck ($mock.downloads -eq 0) 'no premature download'
        $mock.mode = 'full'
        Test-Refusal { Save-Fixture } 'места для распаковки'
        $mock.mode = ''
        Test-Refusal { Save-NekoLiveOffer -Directory $target -Offer $before -Progress {
            param($Caption, $Done, $Total)
            if ($Caption -ceq 'ZIP' -and $Done -gt 0) { throw 'cancelled' }
        } } 'cancelled'
        $data.size_in_bytes++
        Test-Refusal { Save-Fixture } 'полностью'
        $data.size_in_bytes -= 2
        Test-Refusal { Save-Fixture } 'больше данных'
        $data.size_in_bytes++
        $data.digest = 'sha256:' + '0' * 64
        Test-Refusal { Save-Fixture } 'SHA-256 архива'
        foreach ($case in @(
            @('profile', 'Профиль ISO'), @('array', 'Unknown Live ISO profile'), @('packages', 'спис'),
            @('traversal', 'путь'), @('link', 'ссылка'), @('duplicate', 'путь'),
            @('missing', 'пять файлов'), @('oversized', 'размер файла'),
            @('checksum', 'SHA-256 образа'), @('sidecar', 'Checksum mismatch'),
            @('commit', 'коммиту'), @('dirty', 'коммиту'), @('header', 'ISO 9660')
        )) {
            New-DownloadFixture $case[0]
            Test-Refusal { Save-Fixture } $case[1]
        }
        if ($Gpu) {
            New-DownloadFixture 'no-profile'
            Test-Refusal { Save-Fixture } 'Профиль ISO'
            New-DownloadFixture 'duplicate-driver'
            Test-Refusal { Save-Fixture } 'повторяется пакет'
        }
        Assert-DownloadCheck (!(Test-Path -LiteralPath (Join-Path $work 'escaped'))) 'escaped'
        New-DownloadFixture
        Test-Refusal { Save-NekoLiveOffer -Directory $target -Offer (Read-Offer) -Progress {
            param($Caption, $Done, $Total)
            if ($Caption -like '*.iso' -and $Done -gt 0) { throw 'cancelled' }
        } } 'cancelled'
    }
    $offer = Read-Offer
    Assert-DownloadCheck ($offer.State -ceq 'ready' -and $offer.Commit -ceq $commit -and $offer.Run -eq 456) 'metadata'
    $saved = Save-NekoLiveOffer -Offer $offer -Directory ($target + [IO.Path]::DirectorySeparatorChar)
    Assert-DownloadCheck ($offer.Profile -ceq $edition -and $saved.Profile -ceq $edition) 'profile'
    Assert-DownloadCheck ($saved.Path -ceq (Join-Path $published $iso)) 'output name'
    Assert-DownloadCheck ([IO.Directory]::GetFileSystemEntries($published).Count -eq 6) 'six files'
    Assert-DownloadCheck ($saved.Sha256 -eq (Get-FileHash -LiteralPath $saved.Path).Hash) 'image digest'
    Assert-DownloadCheck ([IO.Directory]::GetFileSystemEntries($target).Count -eq 1) 'no partial'
    $count = $mock.downloads
    try { $null = Save-Fixture; throw 'overwrote prior ISO' }
    catch { if ($_.Exception.Message -notmatch 'уже есть') { throw } }
    Assert-DownloadCheck ($count -eq $mock.downloads) 'no duplicate transfer'
    if ($large) {
        foreach ($name in $files) {
            $a = (Get-FileHash -LiteralPath (Join-Path $source $name)).Hash
            $b = (Get-FileHash -LiteralPath (Join-Path $published $name)).Hash
            Assert-DownloadCheck ($a -ceq $b) $name
        }
        Write-Output "LOCAL_ISO commit=$commit zip=$($data.size_in_bytes) sha256=$($saved.Sha256)"
    }
    Write-Output "NEKO_LIVE_DOWNLOAD_PASSED checks=$seen"
} finally {
    # Never recursively remove a caller-provided directory or follow a reparse point.
    $safe = [IO.DirectoryInfo]::new($work)
    $sep = [IO.Path]::DirectorySeparatorChar
    if ($safe.Name -cne $tag -or $safe.Parent.FullName.TrimEnd($sep) -ne [IO.DirectoryInfo]::new($base).FullName.TrimEnd($sep)) {
        throw 'Scratch path changed.'
    }
    foreach ($path in @($work, $target, $published)) {
        if ([IO.Directory]::Exists($path) -and ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Scratch directory redirected.'
        }
    }
    if ([IO.Directory]::Exists($published)) {
        foreach ($name in $files) { [IO.File]::Delete((Join-Path $published $name)) }
    }
    [IO.File]::Delete($archive)
    foreach ($path in @($published, $target, $work)) {
        if ([IO.Directory]::Exists($path)) { [IO.Directory]::Delete($path, $false) }
    }
    Remove-Module $module
}
