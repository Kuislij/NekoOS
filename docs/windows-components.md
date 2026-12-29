# Зависимости Windows-программ

[№84](https://github.com/Kuislij/NekoOS/issues/84) разделяет анализ файла,
установку проверенного компонента и исправление поведения Win32.
Запрос неизвестной библиотеки не даёт разрешения на загрузку.

## Что удалось проверить

[Отчёт](validation/components-inventory-2026-12-29.json) получен на собственных
сборках MSVC и Roslyn. Проверка читала выбранные файлы в Linux без исполнения
кода Windows. Подбор поставщика для файлов пользователя выключен.

| Образец | Наблюдение | Ограничение |
|---|---|---|
| Start.exe x86 и Editor.exe x64 | Два разных заголовка PE. Оба видны в одном комплекте | Упаковщик не определяет архитектуру следующего процесса |
| Shared.exe x86 и x64 | Обычный импорт VCRUNTIME140.dll обеих архитектур | Из имени неизвестна минимальная сборка пакета Visual C++ |
| Editor.exe и Shared.exe | NoteMath.dll есть в таблице отложенного импорта | Момент запроса нужно проверить во время работы |
| Две версии NoteMath.dll | Локальная библиотека другой разрядности выделяется как несовместимая | Совпадение архитектуры оставляет статус непроверенным |
| Classic.exe | AnyCPU, CLR v4.0, целевая версия .NET Framework 4.8 из конфигурации | При исключении файла настроек точный целевой пакет неизвестен |
| Modern.dll | x64, Microsoft.NETCore.App 8.0.0 из runtimeconfig | Фактическая версия среды определяется при запуске |
| Манифесты | Найдено требование Common Controls 6 во встроенном ресурсе и в отдельном файле | Фактический выбор загрузчика ещё нужно проверить |

Команда читает только переданные имена в одной папке. Отклоняются ссылки,
конфликт регистра, неполный PE и конфигурация без соответствующего EXE или DLL.
На вход допускаются до 128 файлов с общим пределом 64 МиБ. Для PE действует
лимит 16 МиБ, для конфигурации 128 КиБ. Произвольные отложенные вызовы
`LoadLibrary`, содержимое самораспаковывающихся файлов и происхождение
издателя по этой информации определить нельзя.

При разборе используем [формат PE](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format),
[манифесты сборок](https://learn.microsoft.com/en-us/windows/win32/sbscs/assembly-manifests),
[параметры CLR](https://learn.microsoft.com/en-us/dotnet/framework/configure-apps/file-schema/startup/supportedruntime-element)
и [конфигурацию современного .NET](https://learn.microsoft.com/en-us/dotnet/core/runtime-config/).
При выборе [Visual C++](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist?view=msvc-170)
надо сверять целевую архитектуру, версию, пригодность поставщика и условия
использования. Ссылка на описание пакета в документации не используется
как адрес для автоматической установки.

## Повторить анализ

В Linux подготовить кэш Cargo для отдельного проекта. Проверка готового
отчёта работает и без исходного комплекта MSVC.

```sh
python3 -B tools/check_windows_components.py --verify docs/validation/components-inventory-2026-12-29.json
cargo fetch --locked --manifest-path compat/windows/components/Cargo.toml
cargo test --frozen --manifest-path compat/windows/components/Cargo.toml
cargo run --frozen --manifest-path compat/windows/components/Cargo.toml -- -- \
    build/components-03/managed/Classic.exe build/components-03/managed/Classic.exe.config
```

Контрольный набор создаёт `tools/Build-ComponentSamples.ps1 -OutputDirectory <новая папка>`
из PowerShell 7 с MSVC, SDK, Roslyn и соответствующими средами для компиляции.
При работе в WSL передайте UNC-пути Linux-дерева для `-SourceDirectory` и
результата. Установленные библиотеки платформы используются компилятором
как ссылки. В тестовый набор входят только собственные результаты и настройки.

```sh
python3 -B tools/check_windows_components.py --kit build/components-03
NEKO_COMPONENTS_KIT="$PWD/build/components-03" cargo test --frozen \
    --manifest-path compat/windows/components/Cargo.toml --features qa-provider -- --include-ignored
```

Включаемый при сборке модуль `qa-provider` предназначен только для отдельного
стенда. Для команды установки нужны контрольный каталог в системной папке
и непривилегированный профиль. В каталоге закреплены архитектуры, размеры,
хеши и условия локального использования двух версий нашей NoteMath.dll.
План связывает профиль, файл приложения, текущую и запрошенную версию,
канал получения, объём и условия. Для применения нужны отдельные коды
подтверждения плана и согласия с условиями. Модуль не ставит пакеты
Microsoft, не скачивает DLL и не переносит файлы установленной Windows.

В 11 тестах Rust, включая проверку с исходным комплектом, проверены отказ
от условий, конфликт профилей, неполная запись, повреждение, повтор из кэша,
обновление, возврат версии и удаление соседнего профиля. Корректность работы
с файлами не доказывает, что Windows-программа загрузила нужную DLL.
