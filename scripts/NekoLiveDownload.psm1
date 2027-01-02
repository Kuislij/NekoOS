# Windows PowerShell 5.1 and PowerShell 7. Only read Actions metadata and download ZIP bytes.
Set-StrictMode -Version 3.0
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'NekoLive.psm1') -Scope Local
Add-Type -AssemblyName System.IO.Compression

$script:Repository = 'Kuislij/NekoOS'
$script:WorkflowRoot = 'https://github.com/Kuislij/NekoOS/actions/workflows/'
$script:ImageName = 'nekoos-live-x86_64.iso'
$script:Files = @($script:ImageName, 'packages.lock', 'build-info.json', 'archiso-version.txt', 'boot-modes.txt', 'SHA256SUMS')
$script:Reserve = 64MB
$script:MaxImage = 8GB

function Test-NekoBranchName([string]$Branch) {
    if ($Branch -cnotmatch '\A[\p{L}\p{N}_][\p{L}\p{N}._/-]{0,197}\z' -or
        $Branch -match '\.\.|//|/\.|\.lock(/|$)|[./]$') {
        throw 'Проверьте название ветки. Например, main или feature/live.'
    }
}

function Invoke-NekoTransferProgress([scriptblock]$Progress, [string]$Text, [long]$Done, [long]$Total) {
    if ($Progress) { $null = & $Progress $Text $Done $Total }
}

function Copy-NekoLimitedStream {
    param([IO.Stream]$Source, [IO.Stream]$Target, [long]$Expected, [string]$Caption,
          [scriptblock]$Progress, [switch]$Network)
    $hasher = [Security.Cryptography.SHA256]::Create()
    $buf = [byte[]]::new(1MB)
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $idle = [Diagnostics.Stopwatch]::StartNew()
    [long]$received = 0
    try {
        Invoke-NekoTransferProgress $Progress $Caption 0 $Expected
        while ($true) {
            if ($Network) {
                $read = $Source.ReadAsync($buf, 0, $buf.Length)
                while (!$read.Wait(150)) {
                    if ($idle.Elapsed.TotalSeconds -ge 120) { throw 'Прервалась загрузка. Проверьте сеть.' }
                    Invoke-NekoTransferProgress $Progress $Caption $received $Expected
                }
                $count = $read.GetAwaiter().GetResult()
                $idle.Restart()
            } else {
                $count = $Source.Read($buf, 0, $buf.Length)
            }
            if ($count -eq 0) { break }
            $received += $count
            if ($received -gt $Expected) { throw 'Получено больше данных, чем заявлено. Файл отклонён.' }
            $Target.Write($buf, 0, $count)
            $null = $hasher.TransformBlock($buf, 0, $count, $null, 0)
            if ($timer.ElapsedMilliseconds -gt 120) {
                Invoke-NekoTransferProgress $Progress $Caption $received $Expected
                $timer.Restart()
            }
        }
        $null = $hasher.TransformFinalBlock($buf, 0, 0)
        Invoke-NekoTransferProgress $Progress $Caption $received $Expected
        return [PSCustomObject]@{ Bytes = $received; Hash = [BitConverter]::ToString($hasher.Hash).Replace('-', '').ToLowerInvariant() }
    } finally { $hasher.Dispose() }
}

function Invoke-NekoLiveApi {
    param([string]$Endpoint, [IO.Stream]$Destination, [long]$Count, [scriptblock]$Progress)
    if ($Endpoint -cnotmatch '\Aactions/[A-Za-z0-9.?&=_/%-]+\z') { throw 'Недопустимый путь к сборке.' }
    $gh = Get-Command gh -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$gh) { throw 'Установите GitHub CLI и войдите через gh auth login.' }
    $proc = [Diagnostics.Process]::new()
    $start = $proc.StartInfo
    $start.FileName = $gh.Source
    $start.Arguments = 'api --hostname github.com --method GET "repos/' + $script:Repository + '/' + $Endpoint + '"'
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.StandardOutputEncoding = [Text.UTF8Encoding]::new($false)
    $start.EnvironmentVariables['GH_PROMPT_DISABLED'] = '1'
    $start.EnvironmentVariables['GH_NO_UPDATE_NOTIFIER'] = '1'
    foreach ($name in 'GH_DEBUG', 'GH_FORCE_TTY', 'GH_PAGER') { $start.EnvironmentVariables.Remove($name) }
    $started = $false
    try {
        $started = $proc.Start()
        $proc.StandardInput.Close()
        $errors = $proc.StandardError.ReadToEndAsync()
        if ($Destination) {
            $result = Copy-NekoLimitedStream $proc.StandardOutput.BaseStream $Destination $Count 'Загрузка архива' $Progress -Network
        } else {
            $json = $proc.StandardOutput.ReadToEndAsync()
        }
        $watch = [Diagnostics.Stopwatch]::StartNew()
        while (!$proc.WaitForExit(150)) {
            if ($watch.Elapsed.TotalSeconds -ge 45) { throw 'GitHub не ответил вовремя. Повторите запрос.' }
            Invoke-NekoTransferProgress $Progress 'Проверяем сборку на GitHub' 0 0
        }
        if ($proc.ExitCode -ne 0) {
            # Never include the API response or a temporary signed redirect in an error.
            $reason = $errors.GetAwaiter().GetResult()
            if ($reason -match '401|auth login|GH_TOKEN|credentials') { throw 'Нужен вход в GitHub CLI. Выполните gh auth login.' }
            if ($reason -match 'expired|410|404') { throw 'Архив удалён или недоступен. Проверьте сборку и доступ к репозиторию.' }
            if ($reason -match '403') { throw 'GitHub отказал в доступе. Проверьте права на чтение Actions и лимит запросов.' }
            throw 'Не удалось получить данные с GitHub. Проверьте сеть и вход в GitHub CLI.'
        }
        if ($Destination) { return $result }
        $raw = $json.GetAwaiter().GetResult()
        if ($raw.Length -gt 2MB) { throw 'Слишком большой ответ GitHub.' }
        return $raw | ConvertFrom-Json -ErrorAction Stop
    } finally {
        if ($started -and !$proc.HasExited) { $proc.Kill(); $proc.WaitForExit() }
        $proc.Dispose()
    }
}

function ConvertTo-NekoUtc($Date) {
    if ($Date -is [DateTime] -or $Date -is [DateTimeOffset]) { return ([DateTimeOffset]$Date).ToUniversalTime() }
    if ($Date -cnotmatch '\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\z') { throw 'Не удалось подтвердить дату сборки.' }
    return [DateTimeOffset]::Parse($Date, [Globalization.CultureInfo]::InvariantCulture).ToUniversalTime()
}

function Get-NekoLiveOffer {
    [CmdletBinding()]
    param([string]$Branch = 'main', [scriptblock]$Progress, [switch]$Gpu)
    Test-NekoBranchName $Branch
    $workflowFile = if ($Gpu) { 'live-gpu-iso.yml' } else { 'live-iso.yml' }
    $profile = if ($Gpu) { 'live-gpu' } else { 'live' }
    $ref = [Uri]::EscapeDataString($Branch)
    $query = "actions/workflows/$workflowFile/runs?branch=$ref&status=success&event=workflow_dispatch&per_page=1"
    $reply = Invoke-NekoLiveApi -Endpoint $query -Progress $Progress
    $runs = @($reply.workflow_runs)
    $result = [PSCustomObject]@{
        State = 'none'; Branch = $Branch; Profile = $profile; Run = $null; Number = $null
        Workflow = $script:WorkflowRoot + $workflowFile
        Commit = $null; Created = $null; Url = $script:WorkflowRoot + $workflowFile
        Artifact = $null; Bytes = $null; Expires = $null; Digest = $null
    }
    if ($runs.Count -eq 0) { return $result }
    $run = $runs[0]
    if ($runs.Count -ne 1 -or $run.head_branch -cne $Branch -or $run.conclusion -cne 'success' -or
        $run.event -cne 'workflow_dispatch' -or $run.status -cne 'completed' -or
        $run.path -cne ".github/workflows/$workflowFile" -or $run.repository.full_name -ne $script:Repository -or
        $run.head_repository.full_name -ne $script:Repository -or $run.head_sha -cnotmatch '\A[0-9a-f]{40}\z' -or
        [long]$run.id -le 0 -or [long]$run.run_number -le 0) { throw 'Не удалось подтвердить источник и ветку сборки.' }
    $result.Run = [long]$run.id
    $result.Number = [long]$run.run_number
    $result.Commit = $run.head_sha
    $result.Url = "https://github.com/$script:Repository/actions/runs/$($result.Run)"
    $result.Created = ConvertTo-NekoUtc $run.created_at
    $name = "nekoos-${profile}-x86_64-$($result.Number)"
    $query = "actions/runs/$($result.Run)/artifacts?name=$name"
    $reply = Invoke-NekoLiveApi -Endpoint $query -Progress $Progress
    $items = @($reply.artifacts)
    if ($items.Count -eq 0 -and $reply.total_count -eq 0) { $result.State = 'missing'; return $result }
    if ($items.Count -ne 1 -or $reply.total_count -ne 1) { throw 'Для сборки нет однозначного архива Live ISO.' }
    $item = $items[0]
    if ($item.name -cne $name -or $item.workflow_run.id -ne $result.Run -or
        $item.workflow_run.head_sha -cne $result.Commit -or $item.workflow_run.head_branch -cne $Branch -or
        $item.workflow_run.repository_id -ne $run.repository.id -or $item.expired -isnot [bool] -or
        [long]$item.id -le 0 -or [long]$item.size_in_bytes -lt 1 -or [long]$item.size_in_bytes -gt ($script:MaxImage + 64MB)) {
        throw 'Архив не относится к выбранной сборке или имеет неверный размер.'
    }
    $result.Artifact = [long]$item.id
    $result.Bytes = [long]$item.size_in_bytes
    $result.Expires = ConvertTo-NekoUtc $item.expires_at
    if ($item.expired -or $result.Expires -le [DateTimeOffset]::UtcNow) { $result.State = 'expired'; return $result }
    if ($item.digest -cnotmatch '\Asha256:[a-f0-9]{64}\z') { throw 'GitHub не передал SHA-256 архива.' }
    $result.Digest = $item.digest.Substring(7)
    $result.State = 'ready'
    return $result
}

function Get-NekoLiveSpace([string]$Directory) {
    $root = [IO.Path]::GetPathRoot($Directory)
    return [IO.DriveInfo]::new($root).AvailableFreeSpace
}

function Assert-NekoLiveDirectory([string]$Directory) {
    $folder = [IO.DirectoryInfo]::new($Directory)
    if ($folder.FullName.StartsWith('\\') -or !$folder.Exists) { throw 'Выберите существующую локальную папку.' }
    while ($null -ne $folder) {
        if ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Выберите папку без ссылок и перенаправлений.' }
        $folder = $folder.Parent
    }
}

function Expand-NekoLiveFiles {
    param([string]$Directory, [string]$Archive, [string]$Commit, [scriptblock]$Progress,
          [ValidateSet('live', 'live-gpu')][string]$Profile = 'live')
    $stream = [IO.File]::Open($Archive, 'Open', 'Read', 'Read')
    try {
        $zip = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Read, $true)
        try {
            if ($zip.Entries.Count -ne $script:Files.Count) { throw 'В архиве нужен один образ и пять файлов проверки.' }
            [long]$total = 0
            $names = @{}
            foreach ($entry in $zip.Entries) {
                $name = $entry.FullName
                if ($script:Files -cnotcontains $name -or $names.ContainsKey($name)) {
                    throw 'Лишний, повторный или недопустимый путь внутри архива.'
                }
                $kind = ($entry.ExternalAttributes -shr 16) -band 0xf000
                if ($kind -notin 0, 0x8000 -or ($entry.ExternalAttributes -band 0x410)) {
                    throw 'Внутри архива найдена ссылка или папка.'
                }
                $max = switch ($name) {
                    'nekoos-live-x86_64.iso' { $script:MaxImage }
                    'packages.lock' { 16MB }
                    default { 64KB }
                }
                if ($entry.Length -le 0 -or $entry.Length -gt $max) { throw "Недопустимый размер файла $name." }
                $names[$name] = $entry
                $total += $entry.Length
            }
            if ((Get-NekoLiveSpace $Directory) -lt ($total + $script:Reserve)) {
                throw 'Недостаточно места для распаковки образа. Выберите другой диск.'
            }
            # Use only our fixed leaf names. No ZipFile.ExtractToDirectory on an untrusted tree.
            foreach ($name in $script:Files[1..5] + $script:ImageName) {
                $entry = $names[$name]
                $source = $entry.Open()
                try {
                    $target = [IO.File]::Open((Join-Path $Directory $name), 'CreateNew', 'Write', 'None')
                    try {
                        $copy = Copy-NekoLimitedStream $source $target $entry.Length "Проверка $name" $Progress
                        $target.Flush($true)
                    } finally { $target.Dispose() }
                } finally { $source.Dispose() }
                if ($copy.Bytes -ne $entry.Length) { throw "Файл $name обрезан." }
                if ($name -ceq $script:ImageName) { $isoHash = $copy.Hash }
            }
        } finally { $zip.Dispose() }
    } finally { $stream.Dispose() }
    $bundle = Get-NekoLiveContents -IsoDirectory $Directory
    if ($isoHash -cne $bundle.Sha256) { throw 'SHA-256 образа не совпала с манифестом.' }
    $info = $bundle.Info
    # The first standard images predate the profile field. A GPU selection
    # always requires an explicit match and the corresponding package set.
    $actualProfile = 'live'
    if ($info.PSObject.Properties['profile']) { $actualProfile = $info.profile }
    if ($actualProfile -isnot [string] -or $actualProfile -cne $Profile) { throw 'Профиль ISO не совпадает с выбранной сборкой.' }
    $lock = [IO.File]::ReadAllText((Join-Path $Directory 'packages.lock'))
    if ($Profile -ceq 'live-gpu') {
        foreach ($package in 'nvidia-open', 'nvidia-prime', 'nvidia-utils', 'lib32-nvidia-utils',
                 'vulkan-intel', 'lib32-vulkan-intel', 'lib32-sdl3') {
            if ([regex]::Matches($lock, "(?m)^$package [^\s]+\r?$").Count -ne 1) {
                throw "В списке Live GPU отсутствует или повторяется пакет $package."
            }
        }
    } elseif ($lock -cmatch '(?m)^nvidia-open ') { throw 'Неверный список пакетов обычного Live ISO.' }
    if ($info.git_commit -cne $Commit -or $info.source_dirty -isnot [bool] -or $info.source_dirty -or
        $info.profile_sha256 -cnotmatch '\A[a-f0-9]{64}\z' -or $info.snapshot -cnotmatch '\A\d{4}/\d\d/\d\d\z' -or
        $info.archiso -cnotmatch '\A[0-9.]+-[0-9]+\z' -or $info.secure_boot -isnot [bool] -or $info.secure_boot) {
        throw 'Сведения об образе не соответствуют выбранному коммиту или профилю Live.'
    }
    $modes = [IO.File]::ReadAllText((Join-Path $Directory 'boot-modes.txt'))
    $tool = [IO.File]::ReadAllText((Join-Path $Directory 'archiso-version.txt'))
    if ($modes -cne "bios-cd`nuefi-cd`nbios-usb`nuefi-usb`n" -or $tool -cne "archiso $($info.archiso)`n") {
        throw 'Неверный список режимов загрузки или версия archiso.'
    }
    $image = [IO.File]::OpenRead($bundle.Path)
    try {
        $image.Position = 32768
        $header = [byte[]]::new(7)
        if ($image.Read($header, 0, 7) -ne 7 -or [BitConverter]::ToString($header) -cne '01-43-44-30-30-31-01') {
            throw 'В архиве нет ожидаемого образа ISO 9660.'
        }
    } finally { $image.Dispose() }
    return $isoHash
}

function Save-NekoLiveOffer {
    [CmdletBinding()]
    param([Parameter(Mandatory)]$Offer, [Parameter(Mandatory)][string]$Directory, [scriptblock]$Progress)
    if ($Offer.State -cne 'ready') { throw 'Нет доступной сборки для загрузки.' }
    # Re-read by branch, do not trust a stale row or an archive URL from the UI.
    if ($Offer.Profile -isnot [string] -or $Offer.Profile -cnotin @('live', 'live-gpu')) { throw 'Неизвестный профиль Live ISO.' }
    $gpu = $Offer.Profile -ceq 'live-gpu'
    $actual = Get-NekoLiveOffer -Branch $Offer.Branch -Gpu:$gpu -Progress $Progress
    foreach ($field in 'State', 'Branch', 'Profile', 'Workflow', 'Run', 'Number', 'Commit', 'Artifact', 'Digest', 'Bytes', 'Expires') {
        if ($actual.$field -cne $Offer.$field) { throw 'Сборка изменилась или истёк срок хранения. Обновите список.' }
    }
    if ($actual.Expires -le [DateTimeOffset]::UtcNow) { throw 'Срок хранения архива истёк.' }
    $parent = (Get-Item -LiteralPath $Directory -ErrorAction Stop).FullName
    Assert-NekoLiveDirectory $parent
    $prefix = if ($gpu) { 'NekoOS-Live-GPU-' } else { 'NekoOS-Live-' }
    $label = $prefix + $actual.Number + '-' + $actual.Commit.Substring(0, 12)
    $final = Join-Path $parent $label
    if (Test-Path -LiteralPath $final) { throw 'Такая сборка уже есть в папке. Выберите другое расположение.' }
    if ((Get-NekoLiveSpace $parent) -lt (2 * [long]$actual.Bytes + $script:Reserve)) {
        throw 'Недостаточно места для архива и образа. Выберите другой диск.'
    }
    $tag = '.neko-live-' + [Guid]::NewGuid().ToString('N')
    $temp = Join-Path $parent $tag
    $archive = Join-Path $temp 'download.zip'
    $created = $false
    try {
        # New-Item -Name expands wildcard characters in its parent path.
        if (Test-Path -LiteralPath $temp) { throw 'Не удалось создать временную папку.' }
        $null = [IO.Directory]::CreateDirectory($temp)
        $created = $true
        Assert-NekoLiveDirectory $temp
        $stream = [IO.File]::Open($archive, 'CreateNew', 'Write', 'None')
        try {
            $endpoint = "actions/artifacts/$($actual.Artifact)/zip"
            $download = Invoke-NekoLiveApi -Endpoint $endpoint -Destination $stream -Count $actual.Bytes -Progress $Progress
            $stream.Flush($true)
        } finally { $stream.Dispose() }
        if ($download.Bytes -ne $actual.Bytes) { throw 'Загрузка прервалась. Архив получен не полностью.' }
        if ($download.Hash -cne $actual.Digest) { throw 'SHA-256 архива не совпала с данными GitHub.' }
        $sha = Expand-NekoLiveFiles -Directory $temp -Archive $archive -Commit $actual.Commit -Profile $actual.Profile -Progress $Progress
        Assert-NekoLiveDirectory $temp
        [IO.File]::Delete($archive)
        if ([IO.Directory]::GetFileSystemEntries($temp).Length -ne $script:Files.Count) {
            throw 'Содержимое временной папки изменилось.'
        }
        foreach ($name in $script:Files) {
            $path = Join-Path $temp $name
            if (([IO.File]::GetAttributes($path) -band 0x410) -ne 0) { throw 'Содержимое временной папки изменилось.' }
        }
        [IO.Directory]::Move($temp, $final)
        $created = $false
        return [PSCustomObject]@{ Path = Join-Path $final $script:ImageName; Sha256 = $sha; Commit = $actual.Commit; Run = $actual.Run; Profile = $actual.Profile }
    } finally {
        if ($created -and [IO.Directory]::Exists($temp)) {
            Assert-NekoLiveDirectory $temp
            $folder = [IO.DirectoryInfo]::new($temp)
            $sep = [IO.Path]::DirectorySeparatorChar
            if ($folder.Name -cne $tag -or $folder.Parent.FullName.TrimEnd($sep) -ne [IO.DirectoryInfo]::new($parent).FullName.TrimEnd($sep)) {
                throw 'Не удалось подтвердить путь к временной папке.'
            }
            foreach ($name in ($script:Files + 'download.zip')) {
                $file = Join-Path $temp $name
                if ([IO.File]::Exists($file)) { [IO.File]::Delete($file) }
            }
            [IO.Directory]::Delete($temp, $false)
        }
    }
}

Export-ModuleMember -Function Get-NekoLiveOffer, Save-NekoLiveOffer
