# Windows launcher. With no switches, show the Live image picker.
[CmdletBinding(DefaultParameterSetName='Window')]
param(
    [string]$Branch = 'main',
    [switch]$Gpu,
    [Parameter(Mandatory, ParameterSetName='Info')][switch]$InfoOnly,
    [Parameter(Mandatory, ParameterSetName='Download')][string]$Destination,
    [Parameter(ParameterSetName='Download')][switch]$NoExplorer
)

Set-StrictMode -Version 3.0
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'scripts/NekoLiveDownload.psm1') -Scope Local

function Open-NekoLiveResult([string]$Path) {
    # This is an explicit, interactive request. Select the file without mounting the image.
    Start-Process -FilePath (Join-Path $env:SystemRoot 'explorer.exe') -ArgumentList ('/select,"' + $Path + '"')
}

function Show-NekoLiveDialog($Form) {
    $null = $Form.ShowDialog()
}

function Format-NekoLiveOffer($Offer) {
    $edition = if ($Offer.Profile -ceq 'live-gpu') { 'Live GPU' } else { 'Live' }
    if ($Offer.State -eq 'none') { return "В ветке $($Offer.Branch) успешных сборок $edition пока нет." }
    $created = $Offer.Created.ToLocalTime().ToString('dd.MM.yyyy HH:mm')
    $headline = "$edition   ·   Сборка №$($Offer.Number) от $created  ·  $($Offer.Commit.Substring(0,12))"
    if ($Offer.State -eq 'missing') { return "$headline`r`nАрхива на GitHub уже нет. Можно запустить новую сборку вручную." }
    $size = '{0:N2} ГиБ' -f ($Offer.Bytes / 1GB)
    $expires = $Offer.Expires.ToLocalTime().ToString('dd.MM.yyyy HH:mm')
    if ($Offer.State -eq 'expired') { return "$headline`r`nСрок хранения архива ($size) истёк $expires." }
    return "$headline`r`nАрхив $size, доступен до $expires по местному времени."
}

function Show-NekoLiveWindow {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    [System.Windows.Forms.Application]::EnableVisualStyles()
    $win = [Windows.Forms.Form]::new()
    $win.Text = 'NekoOS   ·   Загрузить Live ISO'
    $win.StartPosition = 'CenterScreen'
    $win.Font = [Drawing.Font]::new('Segoe UI', 10)
    $win.AutoScaleDimensions = [Drawing.SizeF]::new(96, 96)
    $win.AutoScaleMode = 'Dpi'
    $win.ClientSize = [Drawing.Size]::new(648, 490)
    $win.FormBorderStyle = 'FixedDialog'
    $win.MaximizeBox = $false
    $win.BackColor = [Drawing.Color]::FromArgb(247,248,251)
    $win.ForeColor = [Drawing.Color]::FromArgb(28,38,53)

    function Add-LiveControl([string]$Kind, [string]$Title, [int]$X, [int]$Y, [int]$W, [int]$H) {
        $item = New-Object -TypeName ('System.Windows.Forms.' + $Kind)
        $item.SetBounds($X, $Y, $W, $H)
        $item.Text = $Title
        if ($Kind -eq 'Button') { $item.UseVisualStyleBackColor = $true }
        if ($Kind -eq 'TextBox') { $item.AutoSize = $false }
        $win.Controls.Add($item)
        return $item
    }

    $title = Add-LiveControl Label 'NekoOS Live   /   x86_64' 24 20 305 36
    $title.Font = [Drawing.Font]::new('Segoe UI', 16, [Drawing.FontStyle]::Bold)
    $gpuToggle = Add-LiveControl CheckBox 'Live GPU   ·   Intel и NVIDIA' 356 22 266 30
    $gpuToggle.Checked = $Gpu.IsPresent
    $null = Add-LiveControl Label 'Ветка' 24 71 63 26
    $ref = Add-LiveControl TextBox $Branch 88 68 367 29
    $ref.AccessibleName = 'Ветка GitHub'
    $lookup = Add-LiveControl Button 'Найти сборку' 468 65 156 32
    $summary = Add-LiveControl Label '' 24 112 600 52
    $details = Add-LiveControl LinkLabel 'Страница сборки' 24 165 175 26
    $details.Visible = $false
    $manual = Add-LiveControl LinkLabel 'Ручной запуск на GitHub' 394 165 230 26
    $manual.TextAlign = 'TopRight'
    $null = Add-LiveControl Label 'Куда сохранить ISO и файлы проверки' 24 206 590 24
    $default = Join-Path $PSScriptRoot 'out'
    if (![IO.Directory]::Exists($default)) { $default = $PSScriptRoot }
    $folder = Add-LiveControl TextBox $default 24 233 431 28
    $folder.ReadOnly = $true
    $folder.AccessibleName = 'Папка для скачивания'
    $choose = Add-LiveControl Button 'Выбрать папку…' 468 230 156 32
    $null = Add-LiveControl Label 'SHA-256 проверяет целостность файлов. Подписи выпуска пока нет.' 24 277 603 24
    $null = Add-LiveControl Label 'Запись на флешку и запуск виртуальной машины выполняются отдельно.' 24 302 603 24
    $feedback = Add-LiveControl Label '' 24 338 600 46
    $bar = Add-LiveControl ProgressBar '' 24 390 600 10
    $save = Add-LiveControl Button 'Скачать и проверить' 24 426 222 40
    $save.Enabled = $false
    $cancel = Add-LiveControl Button 'Закрыть' 468 426 156 40
    $win.CancelButton = $cancel
    $win.AcceptButton = $lookup
    $job = @{ active = $false; cancel = $false; offer = $null; saved = $null }
    $progress = {
        param($Text, $Done, $Total)
        if ($Total -gt 0) {
            $bar.Style = 'Continuous'
            $bar.Value = [int][Math]::Min(100.0, [Math]::Floor(100.0 * $Done / $Total))
            $feedback.Text = '{0}    {1:N1} / {2:N1} МиБ' -f $Text, ($Done/1MB), ($Total/1MB)
        } else {
            $bar.Style = 'Marquee'
            $feedback.Text = $Text
        }
        [Windows.Forms.Application]::DoEvents()
        if ($job.cancel) { throw 'Загрузка отменена.' }
    }

    function Reset-LiveOffer {
        $job.offer = $null
        $job.saved = $null
        $summary.Text = ''
        $feedback.Text = ''
        $save.Enabled = $false
        $save.Text = 'Скачать и проверить'
        $details.Visible = $false
        $bar.Value = 0
    }

    function Invoke-LiveAction([bool]$Download) {
        if ($job.active) { return }
        $job.active = $true
        $job.cancel = $false
        foreach ($control in @($ref, $gpuToggle, $lookup, $choose, $save, $manual, $details)) { $control.Enabled = $false }
        $cancel.Text = 'Отменить'
        $feedback.ForeColor = $win.ForeColor
        try {
            if (!$Download) {
                Reset-LiveOffer
                $null = & $progress 'Ищем последнюю успешную сборку…' 0 0
                $job.offer = Get-NekoLiveOffer -Branch $ref.Text.Trim() -Gpu:$gpuToggle.Checked -Progress $progress
                $summary.Text = Format-NekoLiveOffer $job.offer
                $details.Visible = $null -ne $job.offer.Run
                if ($job.offer.State -eq 'ready') {
                    $feedback.Text = 'Для архива и образа потребуется примерно {0:N2} ГиБ.' -f ((2*$job.offer.Bytes+64MB)/1GB)
                } else { $feedback.Text = 'Автоматическая сборка отключена. Доступна ссылка на GitHub.' }
            } elseif (!$job.saved) {
                $null = & $progress 'Сверяем номер сборки…' 0 0
                $job.saved = Save-NekoLiveOffer -Offer $job.offer -Directory $folder.Text -Progress $progress
            }
            if ($job.saved) {
                $save.Text = 'Показать в Проводнике'
                $feedback.Text = 'Образ проверен и сохранён. SHA-256  ' + $job.saved.Sha256.Substring(0, 16) + '…'
                Open-NekoLiveResult $job.saved.Path
            }
        } catch {
            $feedback.ForeColor = [Drawing.Color]::FromArgb(157, 48, 41)
            $feedback.Text = $_.Exception.Message
        } finally {
            $bar.Style = 'Continuous'
            $bar.Value = if ($job.saved) { 100 } else { 0 }
            foreach ($control in @($ref, $gpuToggle, $lookup, $choose, $manual, $details)) { $control.Enabled = $true }
            $save.Enabled = $null -ne $job.offer -and $job.offer.State -eq 'ready'
            $cancel.Text = 'Закрыть'
            $job.active = $false
        }
    }

    $win.Add_Shown({ Invoke-LiveAction $false })
    $ref.Add_TextChanged({ Reset-LiveOffer })
    $gpuToggle.Add_CheckedChanged({ Reset-LiveOffer })
    $lookup.Add_Click({ Invoke-LiveAction $false })
    $save.Add_Click({ Invoke-LiveAction $true })
    $details.Add_LinkClicked({ if ($job.offer) { Start-Process -FilePath $job.offer.Url } })
    $manual.Add_LinkClicked({
        $file = if ($gpuToggle.Checked) { 'live-gpu-iso.yml' } else { 'live-iso.yml' }
        Start-Process -FilePath "https://github.com/Kuislij/NekoOS/actions/workflows/$file"
    })
    $choose.Add_Click({
        $dialog = [Windows.Forms.FolderBrowserDialog]::new()
        $dialog.Description = 'Выберите папку. Для этой сборки будет создана новая подпапка.'
        $dialog.SelectedPath = $folder.Text
        try {
            if ($dialog.ShowDialog($win) -eq 'OK') {
                $folder.Text = $dialog.SelectedPath
                $job.saved = $null
                $feedback.Text = ''
                $save.Text = 'Скачать и проверить'
                $bar.Value = 0
            }
        } finally { $dialog.Dispose() }
    })
    $cancel.Add_Click({ if ($job.active) { $job.cancel = $true } else { $win.Close() } })
    $win.Add_FormClosing({
        param($sender, $eventArgs)
        if ($job.active -and $eventArgs.CloseReason -eq 'UserClosing') {
            $eventArgs.Cancel = $true
            $job.cancel = $true
        }
    })
    try { Show-NekoLiveDialog $win } finally { $win.Dispose() }
}

if ($MyInvocation.InvocationName -eq '.') { return }
if ($InfoOnly) { Get-NekoLiveOffer -Branch $Branch -Gpu:$Gpu; return }
if ($Destination) {
    $selected = Get-NekoLiveOffer -Branch $Branch -Gpu:$Gpu
    if ($selected.State -ne 'ready') {
        throw ((Format-NekoLiveOffer $selected) + [Environment]::NewLine + $selected.Workflow)
    }
    $result = Save-NekoLiveOffer -Offer $selected -Directory $Destination
    $result
    if (!$NoExplorer) { Open-NekoLiveResult $result.Path }
    return
}
Show-NekoLiveWindow
