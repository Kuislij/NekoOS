#Requires -Version 5.1
# A Windows file picker for the checked Live GPU export. The file path never goes to Linux.
[CmdletBinding()]
param(
    [Parameter(Position=0)][string]$Report,
    [switch]$Json
)
$ErrorActionPreference = 'Stop'

function Read-NekoGpuExport([string]$Source) {
    $file = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Source)
    if ($file -notmatch '^[A-Za-z]:\\[^:]+\.json$' -or
        ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($file))).DriveType -eq [IO.DriveType]::Network) {
        throw 'Выберите файл .json на локальном диске или флешке.'
    }
    $item = Get-Item -LiteralPath $file
    if ($item.PSIsContainer) { throw 'Выберите сам файл отчёта.' }
    for ($dir = $item.Directory; $null -ne $dir; $dir = $dir.Parent) {
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Выберите файл по прямому пути.' }
    }
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Выберите сам файл отчёта.' }
    $reader = [IO.BinaryReader]::new([IO.File]::OpenRead($file))
    try {
        $raw = $reader.ReadBytes(262145)
    } finally { $reader.Dispose() }
    if ($raw.Length -lt 1 -or $raw.Length -gt 262144) { throw 'Размер отчёта должен быть от 1 байта до 256 КиБ.' }

    $process = [Diagnostics.Process]::new()
    $start = $process.StartInfo
    $start.FileName = Join-Path ([Environment]::SystemDirectory) 'wsl.exe'
    $start.Arguments = '-d Ubuntu -u neko --cd /home/neko/src/NekoOS -- python3 -IB tools/arch_gpu_report.py - --json'
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $start.RedirectStandardOutput = $start.RedirectStandardError = $true
    $start.StandardOutputEncoding = [Text.Encoding]::UTF8
    $start.StandardErrorEncoding = [Text.Encoding]::UTF8
    $started = $false
    try {
        $started = $process.Start()
        $out = $process.StandardOutput.ReadToEndAsync()
        $err = $process.StandardError.ReadToEndAsync()
        $inputStream = $process.StandardInput.BaseStream
        if (!$inputStream.WriteAsync($raw, 0, $raw.Length).Wait(20000)) { throw 'WSL не принимает данные.' }
        $inputStream.Close()
        if (!$process.WaitForExit(30000)) { throw 'Программа проверки не ответила за 30 секунд.' }
        if ($process.ExitCode -ne 0) {
            if ($err.Result.Contains('NEKO_GPU_REPORT_FAILED')) {
                throw 'Нужен полный отчёт из Live GPU 1679c21, f59d4ec, 0821473 или 8597425. Выполните проверку в одном окне и сохраните файл заново.'
            }
            throw 'Не удалось запустить проверку в Ubuntu WSL. Проверьте копию NekoOS в /home/neko/src/NekoOS.'
        }
        $result = ConvertFrom-Json -InputObject $out.Result
    } finally {
        if ($started -and !$process.HasExited) { $process.Kill() }
        $process.Dispose()
    }
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { $sha = [BitConverter]::ToString($hasher.ComputeHash($raw)).Replace('-', '').ToLowerInvariant() }
    finally { $hasher.Dispose() }
    $commits = @('8597425335480c4427372da725b7145cb2db9b91', '0821473e76ce91888ea2b2af25dbcea8c4f43ebe',
                 'f59d4ec10f3b32b0c8ee88eb816d79709b5bd42a', '1679c210d54513e311891c0a7a8869fe3aa78fcc')
    if ($result.report_sha256 -cne $sha -or $result.commit -cnotin $commits -or
        $result.physical_verified -isnot [bool] -or $result.physical_verified -or !$result.runs) {
        throw 'Данные проверки не совпадают с выбранным файлом или сборкой.'
    }
    return $result
}

function Format-NekoGpuCase($Case) {
    if ($Case.status -ne 'passed') {
        $messages = @{
            'prime-guest' = 'Виртуальная среда'
            'prime-driver' = 'Нужен драйвер NVIDIA'
            'prime-card' = 'Карта не определена'
            'prime-tool' = 'Проверьте nvidia-prime'
            'prime-abi' = 'Версии библиотек различаются'
            'cancelled' = 'Проверка отменена'
            'input-timeout' = 'Истекло время для ввода'
        }
        $detail = $messages[$Case.reason]
        if (!$detail) { $detail = 'Код ошибки — ' + $Case.reason }
        return [PSCustomObject]@{ Title='Нет измерения'; Detail=$detail }
    }
    $title = switch ($Case.mode) {
        'software' { 'Процессор' }
        'virtual' { 'Виртуальная карта' }
        'observed' {
            $vendor = @{'8086'='Intel'; '10de'='NVIDIA'; '1002'='AMD'}[$Case.pci.Substring(0,4)]
            "$vendor $($Case.pci)  ·  $($Case.evidence)"
        }
        default { 'Карта не подтверждена' }
    }
    $detail = '{0:N2} мс  ·  CPU {1:N1}%' -f ($Case.p95_ns / 1000000), $Case.cpu_percent
    return [PSCustomObject]@{ Title=$title; Detail=$detail }
}

function New-NekoGpuWindow($Data) {
    Add-Type -AssemblyName PresentationFramework
    # Only the versioned layout is XAML. All measured values are plain text.
    $layout = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'scripts\NekoGpuReport.xaml'))
    $window = [Windows.Markup.XamlReader]::Parse($layout)
    $window.MaxHeight = [Math]::Max(300, [Windows.SystemParameters]::WorkArea.Height - 30)
    $window.MaxWidth = [Math]::Max(400, [Windows.SystemParameters]::WorkArea.Width - 20)
    $environment = switch ($Data.environment) {
        'none' { 'Виртуализация не обнаружена' }
        'unknown' { 'Среда не определена' }
        default { 'Виртуальная среда  ·  ' + $Data.environment.ToUpperInvariant() }
    }
    if ($Data.report_sha256 -cin @('2e6a6d78343213c180fb9d614651874e7c601387ef643593e3cc648641e29fbd',
                                   'f24dcb2dc67f3412c5c98c0b8ff99f60466ba4bc70980e783e783738d0843b41',
                                   '1dc02fadd7f4cd6528512445d0ea83477fcf0932ba621ca1501b4910af37b031',
                                   'f56ad220eae0d54539e80d48b61fd13089aca2d3786dadb86ba3e8fdfccd9b52')) {
        $environment = 'Пример из виртуальной машины  ·  KVM'
    }
    $window.FindName('Build').Text = 'Live GPU  ' + $Data.commit.Substring(0,7) + '     /     ' + $environment
    if ($Data.output) {
        $window.FindName('Display').Text = $Data.output
        $window.FindName('Display').Visibility = 'Visible'
    }
    $extra = $Data.runs.PSObject.Properties['return']
    $returnWidth = [Windows.GridLength]::new(0)
    if ($extra) {
        $returnWidth = [Windows.GridLength]::new(1, [Windows.GridUnitType]::Star)
        $window.Width = 912
    }
    $window.FindName('ReturnColumn').Width = $returnWidth
    if (!$extra) { $window.FindName('ReturnHeader').Visibility = 'Collapsed' }
    $rows = foreach ($bits in 64,32) {
        foreach ($api in 'OpenGL','Vulkan') {
            $key = $api.ToLowerInvariant() + $bits
            $returned = if ($extra) { Format-NekoGpuCase $extra.Value.$key }
            [PSCustomObject]@{
                Mode="$api  $bits"
                ReturnWidth=$returnWidth
                Returned=$returned
                Auto=(Format-NekoGpuCase $Data.runs.auto.$key)
                Prime=(Format-NekoGpuCase $Data.runs.'nvidia-prime'.$key)
            }
        }
    }
    $window.FindName('Rows').ItemsSource = $rows
    $summary = if ($Data.summary -is [string] -and $Data.summary) {
        $Data.summary
    } else {
        'Обновите рабочую копию NekoOS в Ubuntu WSL, чтобы получить подсказку по результату.'
    }
    $window.FindName('Summary').Text = "$summary По файлу нельзя подтвердить физический запуск."
    $window.FindName('Again').Add_Click({ param($sender, $eventArgs)
        [Windows.Window]::GetWindow($sender).DialogResult = $true
    })
    return $window
}

if ($MyInvocation.InvocationName -eq '.') { return }
if ($Json) {
    if (!$Report) { throw 'Для -Json укажите путь к отчёту.' }
    Read-NekoGpuExport $Report | ConvertTo-Json -Depth 8
    return
}
Add-Type -AssemblyName PresentationFramework
do {
    if (!$Report) {
        $picker = [Microsoft.Win32.OpenFileDialog]::new()
        $picker.Title = 'Открыть отчёт NekoOS Live GPU'
        $picker.Filter = 'Отчёт Live GPU (*.json)|*.json'
        if (!$picker.ShowDialog()) { break }
        $Report = $picker.FileName
    }
    try {
        $view = New-NekoGpuWindow (Read-NekoGpuExport $Report)
        if (!$view.ShowDialog()) { break }
    } catch {
        $choice = [Windows.MessageBox]::Show($_.Exception.Message, 'Графика NekoOS', 'OKCancel', 'Warning')
        if ($choice -ne 'OK') { break }
    }
    $Report = $null
} while ($true)
