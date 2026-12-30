#Requires -Version 7.3
# Evaluate only public PCI model codes against the Linux build. No elevation.
[CmdletBinding()]
param(
    [ValidatePattern('^/home/neko/src/NekoOS(?:/build/[-_a-zA-Z0-9]+)?$')]
    [string]$LinuxCheckout = '/home/neko/src/NekoOS',
    [switch]$Json
)
$ErrorActionPreference = 'Stop'
$codes = @(foreach ($controller in Get-CimInstance -ClassName Win32_VideoController -Property PNPDeviceID) {
    if ($controller.PNPDeviceID -notmatch '^PCI\\VEN_([0-9A-F]{4})&DEV_([0-9A-F]{4})(?:&|\\|$)') {
        throw 'Не у всех видеоадаптеров есть код PCI. Проверьте конфигурацию из самой NekoOS.'
    }
    ('{0}:{1}' -f $Matches[1], $Matches[2]).ToLowerInvariant()
})
if ($codes.Count -lt 1 -or $codes.Count -gt 16) { throw 'Не удалось определить набор видеокарт.' }
$codes = @($codes | Sort-Object)
$lines = & wsl.exe -d Ubuntu -u neko --cd $LinuxCheckout -- python3 -IB tools/arch_graphics_compare.py --pci @codes
if ($LASTEXITCODE) { throw 'Не удалось проверить шаблон NekoOS. Соберите его через bash os arch build --reuse в WSL.' }
$report = $lines | ConvertFrom-Json
if ($report.scope -cne 'pci-id-replay' -or ($report.cards.pci -join ',') -cne ($codes -join ',') -or
    $report.reads -ne 2 -or $report.physical_linux_tested -isnot [bool] -or $report.physical_linux_tested -or
    $report.can_install -isnot [bool] -or $report.can_install) {
    throw 'Результат не совпадает с исходными данными.'
}
$report | Add-Member -NotePropertyName source -NotePropertyValue 'Win32_VideoController'
if ($Json) {
    $report | ConvertTo-Json -Depth 10
    return
}
Write-Output "Модели из Windows и варианты для NekoOS ($($report.template_kernel))"
foreach ($card in $report.cards) {
    $branch = if ($card.branch -cin @('470','580','615')) { "  ·  ветка $($card.branch)" } else { '' }
    Write-Output "  $($card.pci)  $($card.model)  [$($card.family)]$branch"
}
foreach ($plan in $report.plans) {
    Write-Output ('  {0} → {1} пак., загрузить {2:N1} МиБ, файлы {3:N1} МиБ' -f
        $plan.key, $plan.count, ($plan.download / 1MB), ($plan.installed / 1MB))
}
if ($report.reasons -ccontains 'branch-conflict') {
    Write-Output 'В проверенном выпуске нет общего драйвера для всех карт NVIDIA. Сохраните текущую версию.'
} elseif (!$report.plans.Count) {
    Write-Output 'Для этой комбинации автоматический подбор отключён.'
}
Write-Output 'Установка отключена. Для проверки реальных драйверов и ускорения загрузите NekoOS на этом компьютере.'
