# Единый центр приложений и совместимость пакетов

[Каталог исследования](README.md) · [Очередь разработки](../tasks.md)

Обзор от 30 декабря 2026 года. Рекомендации относятся к задачам №22–27
и №88. Ссылки на код закреплены за просмотренными ревизиями. Указаны даты
коммитов. Результаты CI взяты из опубликованных записей разработчиков.
В рамках обзора компоненты не устанавливали и новые тесты не запускали.

## Вывод для NekoOS

Сохранить [центр Xfce](../apps.md) и [общий план CLI](../../arch/airootfs/usr/local/lib/nekoos/apps/neko_apps.py).
Правило сравнения версий внутри одного поставщика уже реализовано.
[№21 и №25](../validation-flatpak-2026-12-29.md) дают проверенный образец
для Mousepad и Ristretto в управляемой VM. В [№88](../windows-preview.md)
есть опыт включения и отката компонента Windows на копиях дисков.
Выпуск для обычного пользователя ещё требует проверки поставки и доверия.

| Вариант | Что взять | Где остановиться |
| --- | --- | --- |
| Относительно быстро | Статический разбор `.SRCINFO`, поиск по метаданным AppStream, примеры проверок смены источника и отзыва ярлыка | Ограничиться чтением и предварительным планом до проверки прав и доверия. |
| Нужна адаптация | Персональные окружения Debian, Ubuntu и Fedora, экспорт ярлыков, сборка AUR и контроль ABI, обновление AppImage | Нужны независимые корни, проверяемый доступ к документам и обратимый переход между версиями. |
| Перенос не оправдан | Второй центр приложений, единый граф разрешения зависимостей всех дистрибутивов, сервер индексации RPM на каждом ноутбуке, общий доступ к HOME по умолчанию | Оставить штатные менеджеры каждого окружения. Объединить в центре выбор и отчёт о результате. |

## Совместимые окружения

### Distrobox · №22, №26

29.12.2026 · [GPL-3.0-only](https://github.com/89luca89/distrobox/blob/92f5ee2a7cd27a38997be3cf55aa64e39f0902f1/internal/inside-distrobox/assets/distrobox-export#L1-L18) · [Go 1.26](https://github.com/89luca89/distrobox/blob/92f5ee2a7cd27a38997be3cf55aa64e39f0902f1/go.mod),
Podman или Docker. Полезна [схема экспорта приложения](https://github.com/89luca89/distrobox/blob/92f5ee2a7cd27a38997be3cf55aa64e39f0902f1/docs/usage/distrobox-export.md).
[Экспортёр](https://github.com/89luca89/distrobox/blob/92f5ee2a7cd27a38997be3cf55aa64e39f0902f1/internal/inside-distrobox/assets/distrobox-export#L558-L595)
переписывает `Exec`, удаляет `TryExec` и `DBusActivatable=true`.
Это объясняет риск старта программы вне нужной среды при простом копировании
чужого ярлыка. Для Xfce формировать собственную запись с проверенным
запускателем и идентификатором установки. При удалении проверять владельца
и текущую версию записи.

В [коде Podman](https://github.com/89luca89/distrobox/blob/92f5ee2a7cd27a38997be3cf55aa64e39f0902f1/pkg/containermanager/providers/podman.go#L195-L269)
есть `--privileged`, исходный HOME и каталоги хоста.
[Другой HOME](https://github.com/89luca89/distrobox/blob/92f5ee2a7cd27a38997be3cf55aa64e39f0902f1/pkg/containermanager/providers/podman.go#L347-L360)
добавляет отдельное монтирование, оставляя исходное. Контейнер от обычного
пользователя сам по себе не защищает его файлы. Сравнить затраты на узкий
профиль Podman и на ограничение штатной интеграции Distrobox.
[Сценарий](https://github.com/89luca89/distrobox/blob/92f5ee2a7cd27a38997be3cf55aa64e39f0902f1/hack/ci/e2e.sh#L95-L150) охватывает создание, вход, обновление,
остановку и повторный вход. [CI прошёл](https://github.com/89luca89/distrobox/actions/runs/52609472300).
Права конкретного приложения в Xfce потребуют отдельного опыта.

### Vanilla OS Apx · №22, №25, №26

25.10.2026 · [GPLv3](https://github.com/Vanilla-OS/apx/blob/6f5920883c2590ba7e05d4dbc26d019c601aaa81/COPYING.md) · [Go 1.25, Vanilla OS SDK, YAML](https://github.com/Vanilla-OS/apx/blob/6f5920883c2590ba7e05d4dbc26d019c601aaa81/go.mod),
[Distrobox и Podman либо Docker](https://github.com/Vanilla-OS/apx/blob/6f5920883c2590ba7e05d4dbc26d019c601aaa81/core/dbox.go#L61-L119).
[Описание стека](https://github.com/Vanilla-OS/apx/blob/6f5920883c2590ba7e05d4dbc26d019c601aaa81/docs/articles/en/working-w-stacks.md)
и [структура Stack](https://github.com/Vanilla-OS/apx/blob/6f5920883c2590ba7e05d4dbc26d019c601aaa81/core/stack.go#L21-L76) разделяют образ, список
пакетов и менеджер. [GenCmd](https://github.com/Vanilla-OS/apx/blob/6f5920883c2590ba7e05d4dbc26d019c601aaa81/core/pkgmanager.go#L127-L151) превращает
описание команды и входные аргументы в массив. Взять разделение схем.
В подписанной карточке NekoOS указывать идентификатор проверенного адаптера,
выпуск, архитектуру и точный образ. Не передавать присланные каталогом команды
на выполнение хосту. [Успешная сборка](https://github.com/Vanilla-OS/apx/actions/runs/40210452254)
по [сценарию CI](https://github.com/Vanilla-OS/apx/blob/6f5920883c2590ba7e05d4dbc26d019c601aaa81/.github/workflows/go.yml) охватывает две архитектуры
и проверку строк перевода. Подтверждения полноценной установки через Xfce
в этой проверке нет.

### blendOS · №22, №26, №88

[GitHub](https://github.com/blend-os/blendOS) помечен как доступный только
для чтения. Для контейнеров найден [проект Blend на GitLab разработчиков](https://git.blendos.co/blendOS/system-tools/blend).
01.02.2026 · [CLI GPL-3.0-or-later](https://git.blendos.co/blendOS/system-tools/blend/-/blob/1c0614cd8aea54aa7679d7e13a76db1a2553fbaf/blend#L1-29) · Python, pexpect, Podman,
для [настроек](https://git.blendos.co/blendOS/system-tools/blend/-/blob/1c0614cd8aea54aa7679d7e13a76db1a2553fbaf/blend-settings/package.json) Electron.
[Инициализация](https://git.blendos.co/blendOS/system-tools/blend/-/blob/1c0614cd8aea54aa7679d7e13a76db1a2553fbaf/init-blend#L85-108) различает apt-get, pacman и dnf.
В файле отмечены [фрагменты Distrobox](https://git.blendos.co/blendOS/system-tools/blend/-/blob/1c0614cd8aea54aa7679d7e13a76db1a2553fbaf/init-blend#L136-173).
При заимствовании проверять их происхождение отдельно.

Полезны [явные привязки команды к среде](https://git.blendos.co/blendOS/system-tools/blend/-/blob/1c0614cd8aea54aa7679d7e13a76db1a2553fbaf/user#L115-136)
и [выбор контейнера в интерфейсе](https://blendos.co/install/post-install/container-guide/).
В [параметрах создания контейнера](https://git.blendos.co/blendOS/system-tools/blend/-/blob/1c0614cd8aea54aa7679d7e13a76db1a2553fbaf/blend#L173-217) есть общие пространства
имён, корень хоста и HOME. Для NekoOS сохранить явное различие двух сборок
и подтверждение смены поставщика. Конфигурацию доступа и замену системных
пакетов не переносить. В [дереве этого коммита](https://git.blendos.co/blendOS/system-tools/blend/-/tree/1c0614cd8aea54aa7679d7e13a76db1a2553fbaf) отдельный набор тестов
экспорта и отката не обнаружен.

## Каталог и выбор версии

### bauh · №23, №25, №27

13.10.2024 · [Zlib](https://github.com/vinifmor/bauh/blob/b1ea479a3aed504e0ddc329f2474e9a93331927c/LICENSE) · [Python, PyQt5, requests, PyYAML](https://github.com/vinifmor/bauh/blob/b1ea479a3aed504e0ddc329f2474e9a93331927c/requirements.txt).
В [интерфейсе адаптера](https://github.com/vinifmor/bauh/blob/b1ea479a3aed504e0ddc329f2474e9a93331927c/bauh/api/abstract/controller.py) разделены
поиск, требования обновления и результат транзакции.
[Общий диспетчер](https://github.com/vinifmor/bauh/blob/b1ea479a3aed504e0ddc329f2474e9a93331927c/bauh/view/core/controller.py#L38-L54) маршрутизирует
операции по типу пакета. В [тестах AUR](https://github.com/vinifmor/bauh/blob/b1ea479a3aed504e0ddc329f2474e9a93331927c/tests/gems/arch/test_aur.py)
есть один рецепт с несколькими пакетами, в [тестах Debian](https://github.com/vinifmor/bauh/blob/b1ea479a3aed504e0ddc329f2474e9a93331927c/tests/gems/debian/test_aptitude.py)
есть разбор вывода aptitude с подставным исполнителем. Это полезные примеры
для контракта адаптера. Ревизия старая, [обработчик Debian](https://github.com/vinifmor/bauh/blob/b1ea479a3aed504e0ddc329f2474e9a93331927c/bauh/gems/debian/controller.py)
сам по себе не даёт отдельного корня Ubuntu в Arch. Второй графический
интерфейс и этот набор зависимостей не требуются.

### AppStream · №22, №25, №26

29.12.2026 · [LGPL-2.1-or-later, GLib, libxml2, libfyaml, XMLB](https://github.com/ximion/appstream/blob/769240a66bb0db22500a555c00994740ff4b105a/meson.build).
[Пул метаданных](https://github.com/ximion/appstream/blob/769240a66bb0db22500a555c00994740ff4b105a/src/as-pool.c#L907-L995) полезен для поиска, перевода
названий и сопоставления кандидатов. У [Data ID](https://github.com/ximion/appstream/blob/769240a66bb0db22500a555c00994740ff4b105a/src/as-component.c#L1258-L1281)
срок действия ограничен сеансом. Привязку поставщика хранить в собственной
записи NekoOS, отдельно от отображаемого названия и результата поиска.
[Тесты поиска](https://github.com/ximion/appstream/blob/769240a66bb0db22500a555c00994740ff4b105a/tests/test-pool.c#L409-L529) охватывают смешанный регистр
и идентификатор сборки Flatpak. В [прогоне Build Test](https://github.com/ximion/appstream/actions/runs/52600797008)
проверки Ubuntu LTS, Fedora Stable и Debian Stable прошли. Два задания
Debian прервались на подготовке окружения до запуска самих тестов.

### Flatpak · №21, №25, №88

03.12.2026 · [libflatpak LGPL-2.1-or-later](https://github.com/flatpak/flatpak/blob/7f83d9ed987b3bc00aeff005cca4ff7df09f635a/common/flatpak-transaction.c#L1-L15) ·
[GLib, OSTree, libarchive](https://github.com/flatpak/flatpak/blob/7f83d9ed987b3bc00aeff005cca4ff7df09f635a/meson.build).
В [сигнале ready](https://github.com/flatpak/flatpak/blob/7f83d9ed987b3bc00aeff005cca4ff7df09f635a/common/flatpak-transaction.c#L1393-L1409) доступен полный
план после разрешения ссылок до коммитов. Тут ещё возможна отмена.
Использовать существующий [адаптер NekoOS](../../arch/airootfs/usr/local/lib/nekoos/apps/flatpak_store.py)
как пример повторной сверки состава, прав и места при подтверждении.
[Тест изменения конфигурации источника](https://github.com/flatpak/flatpak/blob/7f83d9ed987b3bc00aeff005cca4ff7df09f635a/tests/test-update-remote-configuration.sh#L42-L65)
проверяет сохранение проверки подписей. [CI прошёл](https://github.com/flatpak/flatpak/actions/runs/47215887220).
[Возврат системного диска](../flatpak.md) оставляет пользовательские сборки
в HOME. Для каждого нового поставщика нужно отдельно описать эту границу.

### openSUSE libsolv · №22, №24, №26

18.12.2026 · [BSD-3-Clause](https://github.com/openSUSE/libsolv/blob/3256b93366b5b80d20dd200eb3eb013477aea48d/LICENSE.BSD) · C, [опции поддержки RPM, DEB,
Arch и сжатия](https://github.com/openSUSE/libsolv/blob/3256b93366b5b80d20dd200eb3eb013477aea48d/CMakeLists.txt#L16-L45). [Тип дистрибутива](https://github.com/openSUSE/libsolv/blob/3256b93366b5b80d20dd200eb3eb013477aea48d/src/pool.c#L140-L168)
задаётся для целого пула. [Сравнение версий](https://github.com/openSUSE/libsolv/blob/3256b93366b5b80d20dd200eb3eb013477aea48d/src/evr.c#L312-L343) зависит
от семантики дистрибутива и сборки библиотеки. В [тестах](https://github.com/openSUSE/libsolv/blob/3256b93366b5b80d20dd200eb3eb013477aea48d/test/testcases/evrcmp/caret.t)
есть предрелизы и специальные символы RPM, в [примере Debian](https://github.com/openSUSE/libsolv/blob/3256b93366b5b80d20dd200eb3eb013477aea48d/test/testcases/selection/debian.t)
проверяется выбор архитектуры. [CI прошёл](https://github.com/openSUSE/libsolv/actions/runs/50318144438).
Если понадобится объяснять конфликт зависимостей до установки, сравнивать
прогноз отдельно для каждого выпуска со штатным менеджером этого выпуска.
Итоговый план утверждает менеджер соответствующей среды. Сортировать между
собой номера ревизий Arch, Ubuntu и Fedora нельзя.

## Сборка, зависимости и автономные файлы

### Arch alpm-srcinfo · №23

23.12.2026 · [Apache-2.0 OR MIT, Rust 1.95](https://gitlab.archlinux.org/archlinux/alpm/alpm/-/blob/35146a6fe3d4ce15f6ac35c5f1fc02917c8efcbe/Cargo.toml#L1-13).
[Крейт 0.7.0](https://gitlab.archlinux.org/archlinux/alpm/alpm/-/blob/35146a6fe3d4ce15f6ac35c5f1fc02917c8efcbe/alpm-srcinfo/Cargo.toml) использует winnow и типы ALPM.
[Парсер](https://gitlab.archlinux.org/archlinux/alpm/alpm/-/blob/35146a6fe3d4ce15f6ac35c5f1fc02917c8efcbe/alpm-srcinfo/src/source_info/parser.rs) и [описание формата](https://gitlab.archlinux.org/archlinux/alpm/alpm/-/blob/35146a6fe3d4ce15f6ac35c5f1fc02917c8efcbe/alpm-srcinfo/README.md)
дают способ разобрать уже опубликованный `.SRCINFO` без исполнения рецепта.
Есть тесты [корректных входов](https://gitlab.archlinux.org/archlinux/alpm/alpm/-/blob/35146a6fe3d4ce15f6ac35c5f1fc02917c8efcbe/alpm-srcinfo/tests/correct.rs)
и [ошибок](https://gitlab.archlinux.org/archlinux/alpm/alpm/-/blob/35146a6fe3d4ce15f6ac35c5f1fc02917c8efcbe/alpm-srcinfo/tests/parse_errors.rs). Результат CI этой
ревизии не подтверждён. Сначала проверить версию Rust на стенде.
Для предварительного просмотра показывать также изменения `PKGBUILD`
и install-скриптов как текст. Сведения `.SRCINFO` могут разойтись с фактической
сборкой. При расхождении остановить публикацию.

### Arch devtools · №23, №24

15.12.2026 · [GPL-3.0-or-later](https://gitlab.archlinux.org/archlinux/devtools/-/blob/ba955c9f1b74c34afe5b47e3d00e494845e7269b/src/makechrootpkg.in#L1-23) · Bash,
makepkg, arch-nspawn, bsdtar и readelf.
[Чистая сборка](https://gitlab.archlinux.org/archlinux/devtools/-/blob/ba955c9f1b74c34afe5b47e3d00e494845e7269b/doc/man/makechrootpkg.1.asciidoc) полезна для повторения
одинакового снимка Arch. Существенная граница проходит до входа в chroot.
[Проверка источников](https://gitlab.archlinux.org/archlinux/devtools/-/blob/ba955c9f1b74c34afe5b47e3d00e494845e7269b/src/makechrootpkg.in#L255-264) вызывает makepkg,
а [подготовка сборки](https://gitlab.archlinux.org/archlinux/devtools/-/blob/ba955c9f1b74c34afe5b47e3d00e494845e7269b/src/makechrootpkg.in#L392-416) выполняет
`source PKGBUILD` от пользователя сборки до запуска arch-nspawn.
Поэтому весь процесс, включая подготовку, проводить внутри одноразовой
VM без личных файлов и ключей. Не использовать этот инструмент для
предпросмотра недоверенного рецепта.

[find-libdeps и find-libprovides](https://gitlab.archlinux.org/archlinux/devtools/-/blob/ba955c9f1b74c34afe5b47e3d00e494845e7269b/src/find-libdeps.in#L65-92) читают
класс ELF и динамические записи. У режима зависимостей есть фильтр
по биту исполнения. Для №24 дополнительно учитывать плагины, версии
символов, косвенные связи и фактическую загрузку. В [GitLab CI](https://gitlab.archlinux.org/archlinux/devtools/-/blob/ba955c9f1b74c34afe5b47e3d00e494845e7269b/.gitlab-ci.yml#L23-31)
описан запуск Bats, например [тесты имён машин](https://gitlab.archlinux.org/archlinux/devtools/-/blob/ba955c9f1b74c34afe5b47e3d00e494845e7269b/test/case/lib/util/machine.bats).
Подтверждения обработки смены ABI на наших пакетах это не даёт.

### openEuler pkgship · №24, №26

25.12.2025 · [Gitee, MulanPSL-2.0](https://gitee.com/openeuler/pkgship/blob/74732335b3648f906d98c0132323a631cae85353/LICENSE) ·
[версия 3.0.0, Python, Redis, Elasticsearch, Flask](https://gitee.com/openeuler/pkgship/blob/74732335b3648f906d98c0132323a631cae85353/pkgship.spec).
Сопоставить [зависимости сборки](https://gitee.com/openeuler/pkgship/blob/74732335b3648f906d98c0132323a631cae85353/packageship/packageship/application/core/depend/build_depend.py)
и [обратные связи исходных и бинарных пакетов](https://gitee.com/openeuler/pkgship/blob/74732335b3648f906d98c0132323a631cae85353/packageship/packageship/application/core/depend/be_depend.py).
[Проверки CLI](https://gitee.com/openeuler/pkgship/blob/74732335b3648f906d98c0132323a631cae85353/test/test_module/test_cmd/test_be_depend_cmd.py) рассматривают
ошибки ответов сервиса. Прохождение CI не подтверждено. Использовать идею
отдельных графов для объяснения, почему пакет надо пересобирать. Индекс
RPM не устанавливает совместимость двоичных интерфейсов Arch, а отдельная
серверная инфраструктура избыточна для локального каталога.

### Mock из экосистемы Fedora · №26

15.12.2026 · [GPL-2.0-or-later, Python, RPM, systemd](https://github.com/rpm-software-management/mock/blob/83ce69ee7c8ece11ff4df9069ad186cb1dbae56c/mock/mock.spec#L20-L76).
[Модуль buildroot_lock](https://github.com/rpm-software-management/mock/blob/83ce69ee7c8ece11ff4df9069ad186cb1dbae56c/mock/py/mockbuild/plugins/buildroot_lock.py#L37-L84)
сохраняет состав среды сборки и адреса пакетов.
[Тесты](https://github.com/rpm-software-management/mock/blob/83ce69ee7c8ece11ff4df9069ad186cb1dbae56c/mock/tests/test_buildroot_lock.py) включают отсутствие пакета
в источнике. [Задания Tox прошли](https://github.com/rpm-software-management/mock/actions/runs/49560290261).
Отдельно описан [сценарий повторной сборки с DNF4 и DNF5](https://github.com/rpm-software-management/mock/blob/83ce69ee7c8ece11ff4df9069ad186cb1dbae56c/behave/features/hermetic-build.feature),
его исполнение не подтверждено. Заимствовать структуру списка входов
для диагностики и восстановления. Разделить ключи репозитория, версии,
архитектуры, контрольные суммы и поколение корня. Mock решает задачу
[сборки SRPM](https://github.com/rpm-software-management/mock/blob/83ce69ee7c8ece11ff4df9069ad186cb1dbae56c/docs/feature-hermetic-builds.md), для запуска редактора
в пользовательском сеансе нужен собственный жизненный цикл окружения.

### libappimage · №27

26.12.2026 · [MIT с оговоркой об отдельных файлах и зависимостях](https://github.com/AppImage/libappimage/blob/b3b37bae1a87bb2c104d51173475c0a488e43b66/LICENSE)
· C++, [libsquashfuse, libarchive и опции сборки](https://github.com/AppImage/libappimage/blob/b3b37bae1a87bb2c104d51173475c0a488e43b66/cmake/dependencies.cmake#L47-L105).
[Определение формата](https://github.com/AppImage/libappimage/blob/b3b37bae1a87bb2c104d51173475c0a488e43b66/src/libappimage/core/AppImage.cpp#L51-L78)
и [обход SquashFS](https://github.com/AppImage/libappimage/blob/b3b37bae1a87bb2c104d51173475c0a488e43b66/src/libappimage/core/impl/TraversalType2.cpp#L40-L58)
позволяют планировать статический разбор Type 2 до первого запуска.
[Тесты чтения и ссылок](https://github.com/AppImage/libappimage/blob/b3b37bae1a87bb2c104d51173475c0a488e43b66/tests/libappimage/core/impl/TestTraversalType2.cpp)
и [регистрации в меню](https://github.com/AppImage/libappimage/blob/b3b37bae1a87bb2c104d51173475c0a488e43b66/tests/libappimage/desktop_integration/TestIntegrationManager.cpp)
существуют. Успешный прогон этой ревизии не подтверждён. Ограничить ресурсы
разбора, не выполнять файл даже ради извлечения сведений. Формат не удостоверяет
автора. Нужна отдельная проверка доверенной подписи или суммы из проверенного
источника. Лицензия библиотеки не распространяется на содержимое образа.

## Что проверять при подключении поставщика

1. **Одна карточка, разные установки.** Сопоставлять приложение по проверенному
   ID, издателю, редакции и пригодности версии. Учитывать [порядок выбора](../strategy.md#совместимость-приложений)
   с приоритетом официального Arch, затем явно одобренной сборки AUR.
   Для варианта хранить поставщика, выпуск, архитектуру, точный пакет
   или коммит и идентификатор окружения. Подмена одноимённым пакетом другого
   автора или смена поставщика без согласия должна прервать операцию.
2. **№22 и №26.** Начать с приложения, которому нужна другая версия библиотеки.
   Для Debian и Ubuntu отдельно закрепить образ и выпуск, проверить цепочку
   [подписанного Release и сумм APT](https://manpages.debian.org/trixie/apt/apt-secure.8.en.html).
   Отдельный локальный DEB не получает это доверие автоматически.
   Для Fedora на своём корне вести rpmdb и запускать её скрипты только там.
   Проверить фактическую политику [DNF5](https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html)
   для метаданных, пакета и локального RPM. В режиме legacy параметр
   `gpgcheck=1` охватывает только пакеты репозитория. При неподтверждённом
   источнике остановить операцию. Ядро, драйвер, системную службу хоста
   из чужого пакета не устанавливать.
3. **Данные и отзыв доступа.** Запустить две версии одновременно. Сравнить
   хеши библиотек Arch и состояние pacman до и после. Открыть из Xfce
   выбранный документ с пробелами и кириллицей. Проверить чтение, разрешённую
   запись, отказ в доступе к соседнему файлу и поведение после отзыва.
   У каждой сборки отдельные настройки. Закрыть программу перед миграцией.
   В случае конфликта сохранить обе версии документа.
4. **№23 и №24.** Проверить несовпадение рецепта с `.SRCINFO`, пакет с двумя
   результатами сборки, смену SONAME и отдельно смену версии символа при том же
   SONAME. Объяснить цепочку пересборки. При обрыве, цикле или провале
   запуска сохранить старое поколение. Не ослаблять отказ системного
   обновителя при неизвестном пакете.
5. **№27 и №88.** При проверке образа заменить файл между просмотром
   и подтверждением. Отклонить изменение. При проверке компонента Windows
   независимо подтвердить версии, подписи, права на распространение, выбор
   обработчика и сохранение более позднего выбора пользователя.
   Отличать установку поддержки на Wine от [независимой подсистемы](../windows-native-plan.md).
6. **Общее завершение.** В CLI и Xfce сверить одинаковый план, размер загрузки
   и место для резерва. Проверить отмену, обновление, перезагрузку, откат,
   удаление и повторную установку. Сопоставить актуальные файлы и сохранения,
   профиль и наличие только действующих ярлыков. В [№25](https://github.com/Kuislij/NekoOS/issues/25)
   сохраняется статус испытанных адаптеров. Результат нового поставщика
   относится к его собственной задаче.

Перед прямым использованием повторить [проверку лицензий](../licenses.md)
по файлам, включённым функциям, транзитивным зависимостям и версии поставки.
Ни один проект из обзора автоматически не получает разрешения на включение.
