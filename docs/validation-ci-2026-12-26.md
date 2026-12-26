# Проверки исходников и ручная сборка Live ISO

Задача [#14](https://github.com/Kuislij/NekoOS/issues/14). В
[предыдущем запуске](https://github.com/Kuislij/NekoOS/actions/runs/52003700071)
обнаружено предупреждение о смене среды Node. В обоих workflow версии
выбраны по тегам официальных репозиториев и закреплены полными SHA
коммитов. Манифесты действий используют Node 24.

| Действие | Версия | Коммит |
| --- | --- | --- |
| actions/checkout | [v7.0.1](https://github.com/actions/checkout/releases/tag/v7.0.1) | [3d3c42e5aac5](https://github.com/actions/checkout/blob/3d3c42e5aac5ba805825da76410c181273ba90b1/action.yml) |
| actions/cache | [v6.1.0](https://github.com/actions/cache/releases/tag/v6.1.0) | [55cc8345863c](https://github.com/actions/cache/blob/55cc8345863c7cc4c66a329aec7e433d2d1c52a9/action.yml) |
| actions/upload-artifact | [v7.0.2](https://github.com/actions/upload-artifact/releases/tag/v7.0.2) | [cf430e030ddb](https://github.com/actions/upload-artifact/blob/cf430e030ddbb5b0abf93d22962f4752f3646cd9/action.yml) |

В [запуске после обновления](https://github.com/Kuislij/NekoOS/actions/runs/52016782712)
отработали checkout, синтаксис 115 shell-файлов и 5 пускателей PowerShell,
проверка подписи выпуска testing и 153 теста. Проверка журнала этого
задания не показала предупреждения о Node. На Windows отдельно выполнен
разбор PowerShell-скриптов в Windows PowerShell и PowerShell 7.

[Быстрые проверки](../.github/workflows/checks.yml) запускаются при push
и pull request с пределом 15 минут. Установка тестовых инструментов
в Ubuntu требует сети. Архивы Arch, установка пакетов на реальную
систему и сборки образов для этого задания не нужны.

После появления каталога проверка также собирает GTK-клиент, проверяет
ярлык через `desktop-file-validate` и требует `vercmp`. В Ubuntu этот
инструмент поставляется с `makepkg`. На первом запуске был установлен
только `pacman-package-manager`, [шаг остановился](https://github.com/Kuislij/NekoOS/actions/runs/52018195031).
После исправления [прошли 178 тестов](https://github.com/Kuislij/NekoOS/actions/runs/52018489657).
Для `050e3da`, включая клиент установки и кнопку на панели, [прошли 189 тестов](https://github.com/Kuislij/NekoOS/actions/runs/52019648388).

[Сборка Live ISO](../.github/workflows/live-iso.yml) доступна только
по ручному запросу. Ограничение 90 минут. Успешный образ хранится 7 дней,
такой же срок действует для диагностических данных. Доступ токена
ограничен чтением содержимого, checkout не оставляет учётные данные.
Облачная сборка в этом цикле не запускалась. Для cache и upload-artifact
проверены манифесты и закрепление версий. Исполнение этих действий
предстоит подтвердить при следующей ручной сборке.
