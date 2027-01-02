#Requires -Version 5.1
# Run in Windows with Ubuntu WSL and the matching Linux checkout. No interactive dialogs.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $root 'Open-NekoGPUReport.ps1')
$sample = Join-Path $root 'docs\validation\live-gpu-usb-2026-12-30.json'
$sha = (Get-FileHash -LiteralPath $sample).Hash
$record = Read-NekoGpuExport $sample
if ($record.report_sha256 -ne $sha -or $record.environment -cne 'kvm' -or
    $record.auto_observed -ne 0 -or $record.prime_observed -ne 0 -or
    $record.problems.Count -ne 8 -or $record.physical_verified) { throw 'Incorrect reference measurement' }

$view = New-NekoGpuWindow $record
try {
    $panel = $view.Content
    $panel.Measure([Windows.Size]::new(720,1000))
    $panel.Arrange([Windows.Rect]::new(0,0,720,[Math]::Ceiling($panel.DesiredSize.Height)))
    $panel.UpdateLayout()
    $rows = $view.FindName('Rows').Items
    if ((($rows.Mode -join ',') -replace ' +',' ') -cne 'OpenGL 64,Vulkan 64,OpenGL 32,Vulkan 32' -or
        $rows[0].Auto.Title -cne 'Процессор' -or $rows[0].Auto.Detail -notmatch '26[,.]57 мс' -or
        $rows[3].Prime.Detail -cne 'Виртуальная среда' -or $view.FindName('Build').Text -notmatch 'Пример' -or
        $view.FindName('Summary').Text -notmatch 'виртуальной' -or !$view.FindName('CloseReport').IsCancel -or
        $view.FindName('Again').ActualWidth -lt 50 -or $panel.ActualHeight -gt 580) {
        throw 'Missing or clipped report controls'
    }
} finally { $view.Close() }

$withDisplay = Join-Path $root 'docs\validation\live-gpu-outputs-usb-2026-12-30.json'
$current = Read-NekoGpuExport $withDisplay
$view = New-NekoGpuWindow $current
try {
    $panel = $view.Content
    $panel.Measure([Windows.Size]::new(720,1000))
    $panel.Arrange([Windows.Rect]::new(0,0,720,[Math]::Ceiling($panel.DesiredSize.Height)))
    $panel.UpdateLayout()
    if ($current.commit -cne '0821473e76ce91888ea2b2af25dbcea8c4f43ebe' -or
        $current.physical_verified -or $view.FindName('Display').ActualHeight -lt 12 -or
        $view.FindName('Display').Text -cne 'Виртуальный экран → virtio_gpu 1af4:1050' -or
        $view.FindName('Build').Text -notmatch 'Пример' -or $panel.ActualHeight -gt 600) {
        throw 'Missing or clipped display route'
    }
} finally { $view.Close() }

$xePath = Join-Path $root 'docs\validation\live-gpu-xe-usb-2027-01-02.json'
$xe = Read-NekoGpuExport $xePath
$view = New-NekoGpuWindow $xe
try {
    if ($xe.commit -cne 'f59d4ec10f3b32b0c8ee88eb816d79709b5bd42a' -or
        $xe.physical_verified -or $xe.auto_observed -ne 0 -or $xe.prime_observed -ne 0 -or
        $view.FindName('Build').Text -notmatch 'f59d4ec.+Пример' -or
        $view.FindName('Display').Text -cne 'Виртуальный экран → virtio_gpu 1af4:1050') {
        throw 'Incorrect GPU report for the first Xe-capable build'
    }
} finally { $view.Close() }

# Use the actual third measurement, including the case where PRIME is unavailable.
$triplet = Read-NekoGpuExport (Join-Path $root 'docs\validation\live-gpu-return-usb-2027-01-02.json')
$view = New-NekoGpuWindow $triplet
try {
    if ($triplet.commit -cne '1679c210d54513e311891c0a7a8869fe3aa78fcc' -or
        $triplet.physical_verified -or $triplet.return_observed -ne 0 -or $triplet.matched_auto -ne 0 -or
        $view.FindName('Build').Text -notmatch '1679c21.+Пример' -or
        $view.FindName('Summary').Text -notmatch 'после PRIME 0/4') {
        throw 'Incorrect GPU report after a fresh automatic run'
    }
    $panel = $view.Content
    $panel.Measure([Windows.Size]::new(884,1000))
    $panel.Arrange([Windows.Rect]::new(0,0,884,[Math]::Ceiling($panel.DesiredSize.Height)))
    $panel.UpdateLayout()
    $view.Dispatcher.Invoke([Windows.Threading.DispatcherPriority]::ApplicationIdle, [Action]{})
    $panel.UpdateLayout()
    $rows = $view.FindName('Rows').Items
    $row = $view.FindName('Rows').ItemContainerGenerator.ContainerFromIndex(0)
    $grid = [Windows.Media.VisualTreeHelper]::GetChild([Windows.Media.VisualTreeHelper]::GetChild($row,0),0)
    if ($grid.ColumnDefinitions[3].ActualWidth -lt 135 -or $rows[0].Returned.Title -cne $rows[0].Auto.Title -or
        $rows[3].Returned.Detail -cne (Format-NekoGpuCase $triplet.runs.'return'.vulkan32).Detail -or
        $view.FindName('ReturnHeader').ActualWidth -lt 135 -or $panel.ActualHeight -gt 630) {
        throw 'Missing column after PRIME'
    }
} finally { $view.Close() }

# A single failed mode must remain visible even when the offloaded run is complete.
$current.summary = 'По счётчикам процесса · автовыбор 3/4 · NVIDIA PRIME 4/4. Автовыбор · OpenGL 32. Кадры рисует CPU. Проверьте драйвер и библиотеки для 32 бит.'
$view = New-NekoGpuWindow $current
try {
    $panel = $view.Content
    $panel.Measure([Windows.Size]::new(720,1000))
    $panel.Arrange([Windows.Rect]::new(0,0,720,[Math]::Ceiling($panel.DesiredSize.Height)))
    $panel.UpdateLayout()
    $notice = $view.FindName('Summary')
    if ($view.FindName('ReturnHeader').ActualWidth -gt 0 -or !$notice.Text.StartsWith($current.summary) -or $notice.Text -notmatch 'нельзя подтвердить' -or
        $notice.ActualHeight -lt 24 -or $panel.ActualHeight -gt 600) {
        throw 'Missing automatic GPU failure or clipped recovery hint'
    }
} finally { $view.Close() }

$mock = [PSCustomObject]@{ status='passed'; mode='observed'; pci='10de:25a2'; evidence='NVML'; p95_ns=16000000; cpu_percent=42 }
if ((Format-NekoGpuCase $mock).Title -cne 'NVIDIA 10de:25a2  ·  NVML') { throw 'Unexpected label' }
$mock.pci = '8086:9a68'
$mock.evidence = 'DRM'
if ((Format-NekoGpuCase $mock).Title -cne 'Intel 8086:9a68  ·  DRM') { throw 'Unexpected Intel label' }

$folder = Get-Item -LiteralPath (Join-Path $root 'out')
if ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Expected local output directory' }
$file = Join-Path $folder.FullName ('Графика [01] & ' + [Guid]::NewGuid().ToString('N') + '.json')
[IO.File]::Copy($sample, $file, $false)
try {
    if ((Read-NekoGpuExport $file).report_sha256 -ne $sha) { throw 'Incorrect handling of Unicode paths' }
    foreach ($bad in @('{"kind":"neko-gpu","kind":"other"}', ('z' * 262145))) {
        [IO.File]::WriteAllText($file, $bad)
        $refused = $false
        try { $null = Read-NekoGpuExport $file }
        catch {
            if ($_.Exception.Message -notmatch 'Нужен полный отчёт|Размер отчёта') { throw }
            $refused = $true
        }
        if (!$refused) { throw 'Invalid measurement accepted' }
    }
} finally { Remove-Item -LiteralPath $file }
if ((Get-FileHash -LiteralPath $sample).Hash -cne $sha) { throw 'Changed reference' }
Write-Output 'GPU Report verified. Four builds, including automatic selection after PRIME, two vendors, two invalid inputs, literal Unicode path.'
