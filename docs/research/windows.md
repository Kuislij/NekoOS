# Собственная подсистема Windows

[Каталог исследования](README.md) · [Очередь разработки](../tasks.md)

Обзор от 30 декабря 2026 года для [№92](https://github.com/Kuislij/NekoOS/issues/92),
[№93](https://github.com/Kuislij/NekoOS/issues/93) и [ADR-030](../adr/0030-native-windows.md).
Изучены исходники, условия лицензий, файлы сборки и выбранные проверки.
Ссылки на код закреплены за ревизиями. Даты у проектов относятся к просмотренным
коммитам. Результаты CI принадлежат авторам. Запусков и заимствований
в рамках обзора не было.

**Самый короткий путь к №92** — использовать доступный в NekoOS разбор
PE для объяснения, какая зависимость первой остановила архиватор или
редактор. Затем реализовать недостающую операцию и проверить её на той же
программе. Замена всего исполнителя на один из внешних проектов рискует
потерять уже проверенное поведение процессов и файлов.

| Решение | Что использовать | Граница применимости |
| --- | --- | --- |
| Относительно быстро | Уже подключённые `object` и `msi`, примеры ошибок из wibo и ReactOS, сценарии запуска Weave | Статическая диагностика и проектирование проверок |
| После адаптации | Разрешение DLL по образцу WINS, соглашения CRT и TLS по MinGW-w64, доставка событий через x11rb, ожидания через ntsync | Нужны свои интерфейсы, правила доступа, диагностика и возврат |
| Глубокая работа | Windows ABI и исключения, окна и GDI, настоящий установщик MSI, звук, Direct3D и Vulkan | Каждый путь требует отдельных испытаний на исходных Windows-сборках |
| Не переносить целиком | Старое ядро Longene, готовый комплект wibo с Wine DLL, компоненты с ложным сообщением об успехе | Теряется независимость или часть подтверждённого поведения |

## Что сохранить в NekoOS

В [№90](../windows-native.md) подтверждены потоки, полный код возврата и запись
документа двумя собственными EXE. В [№91](../windows-pair.md) под контролем
находятся рабочий каталог помощника, права на дескрипторы, завершение обеих
сторон, разделение имён объектов и типизированный реестр. Эти результаты
ограничены собственными тестовыми программами. [Загрузчик](../../compat/windows/native/sealed.rs)
проверяет конкретные сборки. Его проверки нужно оставить как есть.
Для стороннего EXE нужен отдельный общий путь. Хеш подтверждает, какой файл
сравнивается с Windows. Не выбирать реализацию API по хешу или имени программы.

## Загрузчик и приложения

### object

В [планировщике компонентов](../../compat/windows/components/src/image.rs)
уже читаются PE32 и PE32+, обычные и отложенные импорты, CLR и манифесты.
[Зафиксированная версия](../../compat/windows/components/Cargo.lock) — 0.39.1.
[Манифест](https://github.com/gimli-rs/object/blob/e5ffee99b041b9fe12b9b203da587fccecdd72a1/Cargo.toml) допускает Apache-2.0 или MIT. С выбранными
[функциями](../../compat/windows/components/Cargo.toml) в графе этой
библиотеки есть `memchr`.

Полезное расширение №92 — читать [импорт по имени и номеру](https://github.com/gimli-rs/object/blob/e5ffee99b041b9fe12b9b203da587fccecdd72a1/src/read/pe/import.rs#L109-L138),
[перенаправленные экспорты](https://github.com/gimli-rs/object/blob/e5ffee99b041b9fe12b9b203da587fccecdd72a1/src/read/pe/export.rs#L8-L38) и
[перемещения](https://github.com/gimli-rs/object/blob/e5ffee99b041b9fe12b9b203da587fccecdd72a1/src/read/pe/relocation.rs). Есть [пример ожидаемого разбора PE](https://github.com/gimli-rs/object/blob/e5ffee99b041b9fe12b9b203da587fccecdd72a1/crates/examples/testfiles/pe/base.exe.readobj#L257-L270).
Это сократит работу над диагностикой, но порядок реальных вызовов получится
только при исполнении. В отчёте различать статическую зависимость,
неразрешённый импорт при загрузке и первый неудачный вызов. Для
[порядка поиска DLL](https://learn.microsoft.com/en-us/windows/win32/dlls/dynamic-link-library-search-order)
учитывать манифест, контекст активации и уже загруженные модули. Искать только
в разрешённых каталогах приложения и его среды.

### Weave

[4 августа 2026, GPL-3.0](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/LICENSE). У [weave-core](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-core/Cargo.toml)
есть зависимости от `goblin` и `libc`, у [user32](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-user32/Cargo.toml)
от `x11rb` и `fontdue`. Сопоставить [загрузку DLL и вызовы TLS](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-core/src/loader.rs),
[отметки заглушек в таблице импорта](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-core/src/iat.rs#L411-L434)
и [раскрутку стека](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-core/src/unwind.rs#L370).
Для №92 особенно полезны [очередь сообщений](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-user32/src/queue.rs),
[сохранение и возврат состояния GDI](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-gdi32/src/dc.rs#L156-L219)
и [проверки путей, строк и DWORD в реестре](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-core/src/registry.rs#L316).
Подключение второго парсера PE потребует отдельного обоснования.

**Что проверяют сценарии из репозитория**

- **7-Zip.** [Проверка распаковки](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-cli/tests/hello_world.rs#L6270-L6298)
  сравнивает содержимое одного файла. Три [проверки создания и чтения архива](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-cli/tests/quarantined/m13_roundtrip.rs)
  помечены `ignore`. В №92 нужно создать архив из нового дерева с кириллицей,
  проверить, извлечь и сверить все байты. Повторить с повреждением и запретом записи.
- **Notepad++.** [Активный сценарий](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-cli/tests/editor_roundtrip.rs#L35-L104)
  подставляет текст через Scintilla и команду сохранения через сообщение,
  затем [сверяет байты](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-cli/tests/editor_roundtrip.rs#L271-L285).
  При отсутствии образца возможен пропуск. Для NekoOS остаются реальный ввод
  на двух раскладках, Ctrl+S, диалог выбора файла и повторный вход из Xfce.
- **IrfanView.** [Сценарий экспорта](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-cli/tests/hello_world.rs#L2073-L2125)
  использует тестовую подстановку пути, плагин и xdotool.
  [Проверяется сигнатура PNG](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-cli/tests/hello_world.rs#L2300-L2314).
  Для независимой проверки нужно декодировать полученный файл и сопоставить
  размеры и пиксели. Права на программу и плагин проверять отдельно.

В [CreateProcessW](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-kernel32/src/lib.rs#L4574-L4595) игнорируются
аргументы рабочего каталога, среды и наследования дескрипторов. В нашем
опыте Relay должен получить каталог `Pages`. В [ветке ntdll](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-ntdll/src/ntdll.rs#L111-L201)
есть операции над событиями, возвращающие успех без изменения состояния.
Этот вывод ограничен показанными функциями ntdll.
В [запускателе](https://github.com/The-Libre-Project/Weave/blob/93abf0a95598a26a7796dfa07c315df9ec0347cc/weave-cli/src/main.rs#L1974-L1987) возможен переход
к выполнению после сбоя установки фильтра seccomp. Для NekoOS сохранить
отказ при недоступности обязательной защиты и [правила №51](../windows-access.md).

### WINS

[25 декабря 2026, MIT](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/LICENSE). В [описании сборки](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/README.md#L292-L297)
указаны Zig 0.16, bubblewrap, X11, GLX, OpenGL, звуковая среда и SDL2.
Пути для [PE32](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/winrun32.zig) и [PE32+](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/winrun64.zig#L2250)
различаются. В x64 полезны [поиск по номеру и перенаправления](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/winrun64.zig#L2452-L2488), затем
[инициализация зависимостей, TLS и DllMain](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/winrun64.zig#L2562-L2577).
Особенно ценны следующие проверяемые контракты.

- [Потоки и ожидания](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/winrun_threads.zig#L1235-L1510) включают
  конкуренцию, автоматический сброс события, таймаут, выбор первого сигнала,
  ожидание всех объектов и остановленный при создании поток.
- [Обработчик исключений x64](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/winrun_seh64.zig) содержит
  [тест поиска функции](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/winrun_seh64.zig#L1050). Нужно отдельно
  сравнить с Windows обработку C++-исключения через несколько кадров и вызов
  деструкторов. [UCRT](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/winload64_ucrt.zig#L187) в этой реализации
  отождествляет местное время с UTC, что даёт конкретный отрицательный пример.
- [GDI](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/winrun_gdi_fb.zig) и [ввод X11](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/wins_input64_kbd.zig#L249)
  дают примеры преобразования цвета, состояний клавиш и символов.
  Для №93 интересны [Direct3D 9](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/wins_d3d9_gl.zig) и
  [тесты загрузки текстур Direct3D 11](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/wins_d3d11_gl.zig#L3715).
  Для [№87](../validation-harbor-checkpoint-2026-12-30.md) полезен принцип
  [отдельной проверки позиции воспроизведения](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/native/wins_dsound.zig#L2200).
  Это проверка DirectSound. WinMM, Media Foundation и смена звукового выхода
  требуют собственных наблюдений.

[Fallout: New Vegas, Cuphead и Dark Souls III](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/README.md#L36-L45)
остаются заявлениями авторов для конкретных сборок. [Проверка Fallout](https://github.com/DannyBaanks/WINS/blob/4d4d69e91f8e34fee66c31f323bd261588b5631e/tests/test_fallout_pipeline.py)
затрагивает поиск установки и конфигурацию. Она не подтверждает прохождение от запуска
до загрузки сохранения. Для Notepad++ сами авторы отделяют появление окна
от редактирования. Перенос приложения на Linux-движок не входит в №92–93.
Не переносить индивидуальные игровые обходные решения и не обходить DRM
или античиты.

### wibo

[23 декабря 2026, MIT](https://github.com/decompals/wibo/blob/ddca376633840c1b637a1e4f556638c0dd3bd73d/LICENSE). [Загрузчик](https://github.com/decompals/wibo/blob/ddca376633840c1b637a1e4f556638c0dd3bd73d/src/loader.cpp#L369-L398)
ограничивает гостевую программу i386 и PE32. Разрядность самой утилиты
не расширяет набор поддерживаемых EXE. Для [№63](https://github.com/Kuislij/NekoOS/issues/63)
и x86 в №93 полезны [инициализация DLL](https://github.com/decompals/wibo/blob/ddca376633840c1b637a1e4f556638c0dd3bd73d/src/modules.cpp#L870),
[учёт TLS](https://github.com/decompals/wibo/blob/ddca376633840c1b637a1e4f556638c0dd3bd73d/src/tls.cpp) и короткие тесты
[отказа DllMain](https://github.com/decompals/wibo/blob/ddca376633840c1b637a1e4f556638c0dd3bd73d/test/test_dll_attach_failure.c) и
[отсутствующей функции](https://github.com/decompals/wibo/blob/ddca376633840c1b637a1e4f556638c0dd3bd73d/test/test_getprocaddress.c). Проверить коды
ошибок и повторную загрузку после неудачи.

**Условие независимости.** В [CMake](https://github.com/decompals/wibo/blob/ddca376633840c1b637a1e4f556638c0dd3bd73d/CMakeLists.txt#L55)
по умолчанию включён `WIBO_ENABLE_WINE_DLLS`, загружаются
[библиотеки CRT проекта winedll](https://github.com/decompals/wibo/blob/ddca376633840c1b637a1e4f556638c0dd3bd73d/CMakeLists.txt#L144-L173).
[Условия Wine DLL](https://github.com/decompals/wibo/blob/ddca376633840c1b637a1e4f556638c0dd3bd73d/README.md#L101) учитываются отдельно.
Потребуются проверка сборки без этих DLL, состава артефакта и фактически
загруженных модулей. Учесть C++20, mimalloc и вариант с liburing.
У [CI этой ревизии](https://github.com/decompals/wibo/actions/runs/51317732856)
итоговый статус отрицательный, несмотря на отдельные успешные сборки Linux.

### ReactOS

[30 декабря 2026, в корне GPL-2.0](https://github.com/reactos/reactos/blob/51a069d42ccfb5c87de68b99a0ce86e628b83bac/COPYING). Для начала полезны короткие проверки
отдельных функций. У файлов разные лицензии.

| Наблюдение для №92 | Источник и условия |
| --- | --- |
| Загрузить две одноимённые DLL разных версий с контекстом активации и без него | [LoadLibraryExW](https://github.com/reactos/reactos/blob/51a069d42ccfb5c87de68b99a0ce86e628b83bac/modules/rostests/apitests/kernel32/LoadLibraryExW.c), LGPL-2.1-or-later |
| Проверить сохранность состояния потока после неудачи запуска программы | [CreateProcess](https://github.com/reactos/reactos/blob/51a069d42ccfb5c87de68b99a0ce86e628b83bac/modules/rostests/apitests/kernel32/CreateProcess.c), GPL-2.0-or-later |
| Сопоставить запрошенные и фактически выданные права на ключ | [NtCreateKey](https://github.com/reactos/reactos/blob/51a069d42ccfb5c87de68b99a0ce86e628b83bac/modules/rostests/apitests/ntdll/NtCreateKey.c), LGPL-2.1-or-later |
| Сверить ошибки и состояние при работе с критическими секциями | [RtlCriticalSection](https://github.com/reactos/reactos/blob/51a069d42ccfb5c87de68b99a0ce86e628b83bac/modules/rostests/apitests/ntdll/RtlCriticalSection.c), LGPL-2.0-or-later |
| Различить ответы GetMessage и PeekMessage при неверном окне | [GetPeekMessage](https://github.com/reactos/reactos/blob/51a069d42ccfb5c87de68b99a0ce86e628b83bac/modules/rostests/apitests/user32/GetPeekMessage.c), GPL со ссылкой на корневой COPYING |

[Успешная сборка](https://github.com/reactos/reactos/actions/runs/52644692809)
относится к ReactOS. Для переноса достаточно по публичному контракту
воспроизвести на настоящей Windows нужное поведение и записать собственную
проверку NekoOS. Прямой перенос тестов потребовал бы адаптации их окружения
и проверки происхождения каждого файла.

## Установщики MSI

[msi 0.11.1](https://github.com/mdsteele/rust-msi/blob/d9d54af0a1682de73052e115b7729122a8bbf4b2/Cargo.toml) под MIT уже применяется в
[распознавателе](../../compat/windows/runner/formats.rs) и
[разборе метаданных](../../compat/windows/runner/local.rs).
Зависимости включают `cfb`, `byteorder`, `encoding_rs` и `uuid`.
Есть [выборки и соединение таблиц](https://github.com/mdsteele/rust-msi/blob/d9d54af0a1682de73052e115b7729122a8bbf4b2/tests/select.rs) и
[успешная серия tests](https://github.com/mdsteele/rust-msi/actions/runs/41205895769).
Метод [has_digital_signature](https://github.com/mdsteele/rust-msi/blob/d9d54af0a1682de73052e115b7729122a8bbf4b2/src/internal/package.rs#L247-L257)
проверяет только присутствие подписи. Это видно и в
[тесте с фиктивными данными](https://github.com/mdsteele/rust-msi/blob/d9d54af0a1682de73052e115b7729122a8bbf4b2/tests/signature.rs#L21-L35).

Быстрый результат для [№88](../windows-preview.md) — описывать действия
и зависимости установщика до согласия пользователя. Независимая установка
потребует отдельной реализации транзакции. В ReactOS
[обработчики действий](https://github.com/reactos/reactos/blob/51a069d42ccfb5c87de68b99a0ce86e628b83bac/dll/win32/msi/action.c) и
[тесты MSI](https://github.com/reactos/reactos/blob/51a069d42ccfb5c87de68b99a0ce86e628b83bac/modules/rostests/winetests/msi/action.c) имеют заголовки
LGPL-2.1-or-later, а [сборка](https://github.com/reactos/reactos/blob/51a069d42ccfb5c87de68b99a0ce86e628b83bac/dll/win32/msi/CMakeLists.txt#L84-L93)
зависит от компонентов Wine, RPC, COM, cabinet и оконных библиотек.
Использовать как карту зависимостей. Не включать DLL целиком.

Сначала выбрать один оригинальный MSI с известным составом, определить
поддержанные действия и точную причину отказа для остальных. Проверять
план, запуск установленной программы, отмену, [откат после сбоя](https://learn.microsoft.com/en-us/windows/win32/msi/rollback-installation),
ремонт и удаление с сохранением документа. Отдельно проверять разрешения
дочерних процессов и пользовательских действий установщика.
Прежний [опыт с Wine](../windows-installation.md) и успешный Setup.exe
не закрывают этот сценарий.

## Системные механизмы и графика

### Longene и ntsync

[Longene, 28 февраля 2013](https://github.com/tsuibin/longene/blob/c4b7ddf0eab5c2444fbfbe8c0c393e9fa6dae69c/README.md) сочетает
[Linux 2.6.34 и Wine без wineserver](https://github.com/tsuibin/longene/blob/c4b7ddf0eab5c2444fbfbe8c0c393e9fa6dae69c/INSTALL).
[Загрузка PE](https://github.com/tsuibin/longene/blob/c4b7ddf0eab5c2444fbfbe8c0c393e9fa6dae69c/module/ke/binfmt_pe.c), [ожидания](https://github.com/tsuibin/longene/blob/c4b7ddf0eab5c2444fbfbe8c0c393e9fa6dae69c/module/ke/wait.c)
и [объекты процессов](https://github.com/tsuibin/longene/blob/c4b7ddf0eab5c2444fbfbe8c0c393e9fa6dae69c/module/ps/process.c) размещены в модуле ядра.
У этих файлов GPL-2.0-or-later, у дерева [Wine](https://github.com/tsuibin/longene/blob/c4b7ddf0eab5c2444fbfbe8c0c393e9fa6dae69c/wine-1.0-longene/COPYING.LIB)
свои условия LGPL. В GitHub Actions для этой ревизии современного прогона не найдено. Для [№54](https://github.com/Kuislij/NekoOS/issues/54)
сохранить вопрос о цене ожидания нескольких объектов. Патчи и зависимость
от Wine не переносить.

Актуальная альтернатива для сравнения — [штатный драйвер ntsync](https://github.com/torvalds/linux/blob/f69035c81d74357401522b7e4275fa6d7f482a85/drivers/misc/ntsync.c)
в Linux, срез 30 декабря 2026 года. Драйвер под GPL-2.0-only, у
[интерфейса](https://github.com/torvalds/linux/blob/f69035c81d74357401522b7e4275fa6d7f482a85/include/uapi/linux/ntsync.h) есть Linux-syscall-note,
у [самопроверок](https://github.com/torvalds/linux/blob/f69035c81d74357401522b7e4275fa6d7f482a85/tools/testing/selftests/drivers/ntsync/ntsync.c)
GPL-2.0-or-later. Есть сценарии WAIT_ANY, WAIT_ALL, ручного и автоматического
сброса, таймаута и одновременных ожиданий. Доступность `/dev/ntsync`
в конкретной сборке NekoOS пока не установлена.

[Документация](https://github.com/torvalds/linux/blob/f69035c81d74357401522b7e4275fa6d7f482a85/Documentation/userspace-api/ntsync.rst#L30-L67)
описывает раздельные экземпляры и обязанность пользовательского кода
сообщать о смерти владельца мьютекса. В изолированной среде сравнить
со штатным вариантом NekoOS. Разделить несвязанные программы, обеспечить
совместное ожидание у связанных процессов, повторить аварийное завершение
помощника. Измерить время ожидания и CPU при одинаковых данных. При отсутствии
устройства сохранить рабочий путь без него. Только воспроизводимый остаточный
дефект или измеримое отставание оправдывают рассмотрение нового ядра.

### MinGW-w64

На [официальной странице исходников](https://www.mingw-w64.org/source/)
проверить первоисточник перед переносом. В исследованном зеркале от
28 декабря 2026 года [общие условия](https://github.com/mingw-w64/mingw-w64/blob/1ab7bf398d6e72d16186026ec47b37768bfe57eb/COPYING) указаны как ZPL-2.1
с исключениями для отдельных частей. [Стартовый код CRT](https://github.com/mingw-w64/mingw-w64/blob/1ab7bf398d6e72d16186026ec47b37768bfe57eb/mingw-w64-crt/crt/crtexe.c)
помечен Public Domain. Полезны [таблица TLS](https://github.com/mingw-w64/mingw-w64/blob/1ab7bf398d6e72d16186026ec47b37768bfe57eb/mingw-w64-crt/crt/tlssup.c)
и [порядок вызова деструкторов и atexit](https://github.com/mingw-w64/mingw-w64/blob/1ab7bf398d6e72d16186026ec47b37768bfe57eb/mingw-w64-crt/testcases/t_tls_exe_dtor_atexit_order.c).
В [CI](https://github.com/mingw-w64/mingw-w64/actions/runs/52281308211)
есть успешные задания для i686 и x86_64 с MSVCRT и UCRT. Для №92 сравнить
инициализацию и завершение CRT, локаль и TLS каждого потока. Для
[исключений x64](https://learn.microsoft.com/en-us/cpp/build/exception-handling-x64?view=msvc-170)
нужны собственные проверки таблиц и раскрутки. Повторная компиляция чужого
приложения другим компилятором противоречит условиям №92.

### x11rb и DXVK

- **[x11rb](https://github.com/psychon/x11rb/blob/c5bd6a6a3ab8a2bca126190be834a3ffc85a4244/x11rb/Cargo.toml), 14 декабря 2026, MIT или Apache-2.0.**
  Кандидат для связи будущего оконного адаптера на Rust с Xorg.
  [RustConnection](https://github.com/psychon/x11rb/blob/c5bd6a6a3ab8a2bca126190be834a3ffc85a4244/x11rb/src/rust_connection/mod.rs) использует
  `x11rb-protocol`. Есть [пример окна](https://github.com/psychon/x11rb/blob/c5bd6a6a3ab8a2bca126190be834a3ffc85a4244/x11rb/examples/simple_window.rs)
  и [многопоточная проверка на подставном потоке](https://github.com/psychon/x11rb/blob/c5bd6a6a3ab8a2bca126190be834a3ffc85a4244/x11rb/tests/multithread_test.rs).
  [CI ревизии](https://github.com/psychon/x11rb/actions/runs/49400150275)
  не прошёл. В №92 нужно отдельно реализовать очереди Win32, фокус диалогов,
  ввод, перерисовку и [изоляцию окон](../windows-seamless.md). Не выдавать
  стороннему EXE прямой доступ ко всему сеансу Xfce.
- **[DXVK](https://github.com/doitsujin/dxvk/blob/a7345f71f16556deadb4cb3afa4f284e5c976c0c/LICENSE), 29 декабря 2026, zlib/libpng.** Полезны
  [реализация D3D11](https://github.com/doitsujin/dxvk/blob/a7345f71f16556deadb4cb3afa4f284e5c976c0c/src/d3d11/d3d11_device.cpp) и
  [профиль возможностей Vulkan](https://github.com/doitsujin/dxvk/blob/a7345f71f16556deadb4cb3afa4f284e5c976c0c/VP_DXVK_requirements.json).
  [Сборка](https://github.com/doitsujin/dxvk/blob/a7345f71f16556deadb4cb3afa4f284e5c976c0c/meson.build#L152-L212) использует Meson, C++, dxbc-spirv
  и компилятор шейдеров, предусматривает несколько оконных адаптеров.
  [Успешная сборка под Windows](https://github.com/doitsujin/dxvk/actions/runs/52503315355)
  не подтверждает запуск на нашей подсистеме. Сначала использовать
  [имеющиеся сцены](../windows-graphics.md) для сравнения в ветке Proton.
  Для №93 отдельно оценить стоимость границы Win32/COM, поверхности окна
  и синхронизации кадров. Исключить загрузку Wine. Проверять кадр, ввод,
  смену режима и задержку на реальном GPU по №69 и №80.

## Условия следующего решения

До заимствования сверить конкретные файлы и транзитивный граф выбранной
сборки по [правилам проекта](../licenses.md#заимствования-для-подсистемы-windows).
В этом обзоре указаны ключевые зависимости и лицензии изученных частей.
Разрешение на включение стороннего кода, бинарных образцов и данных
в дистрибутив по нему не выдаётся.

Следовать [плану №92 и №93](../windows-native-plan.md). Для архиватора
и редактора закрепить официальные x64-сборки до адаптации и отложить
третью программу. Сопоставить эталон Windows, исходный Wine, применимый
Proton и отдельный запуск в чистой NekoOS. Фиксировать версию, действие,
вход, ответ или код отказа, состав модулей, доступы, состояние после
возврата и первый пробел. Считать отдельно пропуск, заглушку, компонентный
тест и выполненное действие. Перенос в штатный рабочий стол остаётся
отдельным решением.
