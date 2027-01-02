# Компоненты и лицензии

## Основная Arch-база

Новая NekoOS использует официальный Arch bootstrap 2026.09.01 и подписанные
пакеты из снимка репозиториев 2026/09/29. Точные версии пакетов каждой
сборки сохраняются в `out/arch/images/packages.lock`. В шаблоне GRUB
от 29 декабря установлено 526 пакетов. Для старого прототипа на musl
ниже приведён отдельный список.

Лицензионные сведения Arch-пакетов берутся из их метаданных, соответствующих
upstream-исходников и файлов `/usr/share/licenses/`. Сохраняются upstream
уведомления и сведения о происхождении компонентов. Для распространения
образа нужно подготовить перечень фактически включённых пакетов и исходники
или предусмотренный их лицензиями способ получения исходников; одна общая
лицензия не заменяет лицензии всех компонентов.

NekoOS — отдельный проект на базе Arch Linux. Названия Arch Linux, Xfce,
Thunar и других upstream-проектов используются для указания происхождения.
Никакие права на чужие названия и логотипы этим решением не присваиваются.
Подробности — [ADR-024](adr/0024-arch-derived-desktop-base.md).

## Личный игровой профиль

[Инвентаризация](validation/steam-packages-2026-12-30.tsv) содержит все
695 пакетов, включая косвенные зависимости, версии, репозитории,
базовые пакеты, указанные поставщиками лицензии, ссылки и суммы архивов.
Команда `python3 -IB tools/arch_steam_packages.py` сверяет снимок
2026/09/29 с перечнем установленных пакетов, исходным bootstrap и кешем
подписанных файлов. У 107 записей `bootstrap` сумма относится к архиву
из базы Arch. Установленные файлы этих записей получены из проверенного
bootstrap. Для остальных 588 сверяются локальный архив и подпись из базы.
Проверка доверия пакету при установке остаётся за pacman.

* [Steam](https://archlinux.org/packages/multilib/x86_64/steam/) 1.0.0.87-3
  поставляется под условиями Steam Subscriber Agreement. У `steam-devices`
  той же версии лицензия MIT. [Discord](https://archlinux.org/packages/extra/x86_64/discord/)
  1:1.0.160-1 имеет собственные условия. В корне сохранены
  `/usr/share/licenses/steam/steam_subscriber_agreement.txt` и файлы
  `LICENSE.html` и `OSS-LICENSES.html` из `/usr/share/licenses/discord`.
  Подписанные загрузчики получают клиенты от поставщиков отдельно.
  Динамическая поставка клиента, игры и их сред в инвентаризацию pacman
  не входит. Установка клиента не означает одобрение всех его будущих обновлений.
* [python-vdf 4.0-5](https://github.com/solsticegamestudios/vdf/tree/v4.0)
  и [MangoHud 0.8.4-1](https://github.com/flightlessmango/MangoHud/tree/v0.8.4)
  обеих разрядностей используются как готовые пакеты MIT. Сохраняются
  штатные файлы лицензий. [JSON-GLib](https://gnome.pages.gitlab.gnome.org/json-glib/)
  1.10.8-1 обеих разрядностей — LGPL-2.1-or-later. Тестовый `vkcube`
  входит в [vulkan-tools](https://github.com/KhronosGroup/Vulkan-Tools)
  1.4.357.0-1 под Apache-2.0. Для проверки используем фактически поставленную
  Valve утилиту [Steam Runtime Tools](research/graphics-games.md#steam-и-proton).
  NekoOS читает формат журнала и ограниченную часть отчёта. Исходники
  этих проектов в собственный анализатор не переносились.

Отдельный [опыт с контейнером](validation-steam-runtime-2026-12-31.md)
использует готовые архивы только как внешние тестовые программы.
[Steam Linux Runtime 3.0](https://github.com/ValveSoftware/steam-runtime)
содержит пакеты с различными лицензиями. Для выпуска
[3.0.20261110.268881](https://repo.steampowered.com/steamrt-images-sniper/snapshots/3.0.20261110.268881/)
Valve публикует список пакетов, соответствующие исходники и контрольные
суммы. При распаковке в гостевой системе сохранены `VERSIONS.txt` и
файлы `copyright`. [OpenTTD 15.3](https://github.com/OpenTTD/OpenTTD/tree/15.3)
использован в оригинальной сборке Linux Generic с комплектными библиотеками.
Авторы игры, [OpenGFX](https://github.com/OpenTTD/OpenGFX)
и [OpenSFX](https://github.com/OpenTTD/OpenSFX) сохраняют права на код
и материалы своих проектов. Кадры в отчёте документируют их работу
в NekoOS. Код, библиотеки и ресурсы из архивов в NekoOS не переносились.

Игровой профиль собирается локально по выбору пользователя. Бинарные пакеты,
клиенты, образы, игры, ключи и данные аккаунтов не публикуются в репозитории,
Live ISO и артефактах GitHub. Перед распространением образа нужна отдельная
проверка условий, исходников и атрибуции каждой поставляемой версии.

## Тестовый сервер Venus

В [наборе проверки Vulkan](../tests/fixtures/venus/renderer/README.md)
есть патч к virglrenderer 1.2.0-2ubuntu2, Copyright 2020 Google LLC, MIT,
[текст разрешения](../tests/fixtures/venus/renderer/COPYING) и
[уведомления поставщика](../tests/fixtures/venus/renderer/debian-copyright).
Сервер собирается во временном каталоге Ubuntu. В образ NekoOS и репозиторий
не входят готовый исполняемый файл, пакеты разработки и библиотеки Windows.
Источники, версии пакетов, порядок проверки подписей и ограничения
эксперимента перечислены в наборе проверки.

## Live ISO

Live ISO включает свой `out/arch/iso/packages.lock`, а не список дискового
образа. Upstream-лицензии пакетов остаются в `/usr/share/licenses/`.
Шаблоны BIOS/UEFI и mkinitcpio взяты из подписанного archiso **90-1**,
лицензия **GPL-3.0-or-later**. В образе дополнительно сохранены полный
GPL-текст, `AUTHORS.rst` и [описание изменений](../live/UPSTREAM.md)
в `/usr/share/licenses/nekoos-archiso-templates/`.
Соответствующие upstream-исходники шаблонов —
[archiso v90](https://github.com/archlinux/archiso/tree/v90/configs),
собственные изменения — `scripts/arch-iso-build-root.sh` и `live/`.
Артефакт GitHub Actions предназначен для проверки разработки;
полный комплект соответствующих исходников всех включённых пакетов
и процедура публичного Release остаются отдельной задачей выпуска.

## Проверка двух EXE x64

Исходники [программ на C](../compat/windows/probes/native), [компонентов на Rust](../compat/windows/native)
и сценариев проверки в `tools/` написаны для NekoOS. Реализация опирается
на публичные описания формата и интерфейсов, перечисленные в [инструкции](windows-native.md).
Код Windows, системные DLL Microsoft, заголовки SDK и бинарные файлы
программ не добавлены в репозиторий. Для собственных компонентов
репозитория отдельная лицензия распространения не объявлена.

В режиме `--no-default-features --features native-qa` прямые зависимости
`libc`, `serde_json` и `sha2` указывают MIT или Apache-2.0. В [метаданных
двух сборок](validation/native-size-2026-12-29.json) записаны также
версии и лицензионные выражения косвенных зависимостей для x86-64.
Это данные `cargo metadata`. Тексты условий и уведомления авторов находятся
в соответствующих пакетах, версии и суммы закреплены в [Cargo.lock](../compat/windows/Cargo.lock).
Системные библиотеки берутся из пакетов Arch. Wine устанавливается
только на отдельную контрольную копию.

Для [проверки процессов и настроек](windows-pair.md) использованы
[собственные исходники двух программ](../compat/windows/probes/pair).
В [отдельном комплекте Rust](../compat/windows/pair/Cargo.lock) закреплены
те же три прямые зависимости. В репозитории хранятся исходники, хеши
сборок и обезличенные записи, без EXE, системных DLL и файлов SDK.

## Заимствования для подсистемы Windows

Перечень кандидатов в [плане №92 и №93](windows-native-plan.md) задаёт
направления проверки. Само упоминание проекта не означает, что его код
включён в NekoOS или что условия использования уже проверены.

Перед переносом кода, тестов или подключением библиотеки сохраните
в записи о компоненте следующие сведения.

1. Ссылка на первоисточник и конкретный коммит, пути файлов, авторы,
   назначение, изменения NekoOS и соответствующая задача.
2. Лицензия и исключения для каждого выбранного файла, тестовых данных,
   прямых и транзитивных зависимостей фактической сборки. Сверьте тексты
   и заголовки с метаданными, версиями и включёнными функциями.
3. Способ интеграции и распространения, применимые условия MIT, GPL,
   LGPL или другой лицензии. Укажите, где лежат тексты лицензий,
   атрибуция, уведомления, изменения и требуемые исходники или инструкции
   для повторной сборки и компоновки, когда это предусмотрено условиями.
4. Решение для конкретного компонента NekoOS и способ проверки при
   обновлении. Отдельно укажите права на запуск и публикацию тестовых
   программ. Не добавляйте чужие бинарные файлы без права распространения.

Общая лицензия собственного кода NekoOS пока не объявлена. Не предполагайте
совместимость автоматически. При несовместимых или неясных условиях
исключите перенос кода и подготовьте независимую реализацию по публичной
документации и наблюдаемому поведению Windows. Не используйте утечки
исходников Windows.

## XAudio2 в Wine 11.18

[Локальные изменения NekoOS от 31 декабря 2026 года](../compat/windows/media/0003-xaudio-mastering-voice.patch)
для [xaudio_dll.c](https://github.com/wine-mirror/wine/blob/7b3fff76fa5178f6ce0141b2c776afa2a822f101/dlls/xaudio2_7/xaudio_dll.c)
сохраняют [LGPL-2.1-or-later](https://github.com/wine-mirror/wine/blob/7b3fff76fa5178f6ce0141b2c776afa2a822f101/LICENSE).
В заголовке файла указаны Mark Harmstone (2015), Andrew Eikum for CodeWeavers
(2015) и Ethan Lee for CodeWeavers (2018). Исходный заголовок сохраняется.
Встроенная [FAudio](https://github.com/wine-mirror/wine/tree/7b3fff76fa5178f6ce0141b2c776afa2a822f101/libs/faudio)
собирается статически из того же архива без правок. Сохраняются уведомления
Ethan Lee, Luigi Auriemma и MonoGame Team по лицензии zlib в исходных файлах.
У DLL x64 в таблице импорта указаны компоненты Wine `kernel32`, `mfplat`,
`mfreadwrite`, `ntdll`, `ole32`, `propsys` и `ucrtbase`.

[Рецепт эксперимента](../compat/windows/media/README.md#xaudio2-без-устройства-вывода)
сохраняет раздельные сборки с изменением и без него. В Git только исходное
изменение, собственные тесты, сведения о сборке и результаты. До поставки
бинарных файлов отдельно подготовить соответствующие исходники всех
связанных частей, инструкции повторной сборки и тексты лицензий. Эта
проверка не включает публикацию бинарных модулей или сторонней игры.

## Вывод игровых эффектов

В [одноразовой проверке OpenTTD](validation-openttd-effects-2026-12-31.md)
использованы уже имеющиеся пакеты Arch. Версии и лицензии сверены по
записям pacman в проверенном корне NekoOS.

| Пакет | Назначение | Лицензия пакета |
| --- | --- | --- |
| `alsa-lib 1.2.16.1-1` | [Раздельные направления PCM](https://github.com/alsa-project/alsa-lib/blob/v1.2.16.1/src/pcm/pcm_asym.c) и [запись в канал](https://github.com/alsa-project/alsa-lib/blob/v1.2.16.1/src/pcm/pcm_file.c) | LGPL-2.1-or-later |
| `libpulse 17.0+r98+gb096704c0-1` | [pacat](https://man.archlinux.org/man/pacat.1.en) для воспроизведения и pactl для контроля | LGPL-2.1-or-later |
| `pipewire-pulse 1:1.6.9-1` | Звуковой сервер стандартного рабочего сеанса | MIT |

Конфигурация PCM и проверка NekoOS написаны в проекте. Сторонний код
и новые пакеты в образ не добавлялись. Ресурсы OpenSFX и EXE получены
из [закреплённого набора](../tools/arch_openttd_kit.py), в Git их нет.
Условия изменения Wine описаны [отдельно](#xaudio2-в-wine-1118).

## Компоненты диагностического musl-прототипа

| Компонент | Версия | Источник сведений о лицензии |
| --- | --- | --- |
| Linux | 6.12.111 | `COPYING` и `LICENSES/` в upstream tarball; GPL-2.0 |
| BusyBox | 1.37.0 | `LICENSE` в upstream tarball; GPL-2.0 |
| musl | 1.2.6 | `COPYRIGHT` в upstream tarball; MIT и указанные там дополнительные уведомления |
| TinyCC | 0.9.27 | `COPYING` и `RELICENSING` в upstream tarball; LGPL-2.1 с частично перелицензированным кодом |
| Pixman | 0.46.4 | `COPYING` в upstream tarball и `/usr/share/licenses/pixman/COPYING` в образе; MIT |
| xorgproto | 2025.1 | `COPYING-*` в upstream tarball и `/usr/share/licenses/xorgproto/` в образе; набор уведомлений для протоколов и GL |
| xtrans | 1.6.0 | `COPYING` в upstream tarball и `/usr/share/licenses/xtrans/COPYING` в образе; несколько разрешительных уведомлений, метаданные пакета `NOASSERTION` |
| libXau | 1.0.12 | `COPYING` в upstream tarball и `/usr/share/licenses/libxau/COPYING` в образе; MIT-open-group |
| libXdmcp | 1.1.5 | `COPYING` в upstream tarball и `/usr/share/licenses/libxdmcp/COPYING` в образе; MIT-open-group |
| libxcb | 1.17.0 | `COPYING` в upstream tarball и `/usr/share/licenses/libxcb/COPYING` в образе; разрешительная лицензия в стиле MIT |
| libX11 | 1.8.13 | `COPYING` в upstream tarball и `/usr/share/licenses/libx11/COPYING` в образе; несколько разрешительных уведомлений, метаданные пакета `NOASSERTION` |
| libXext | 1.3.7 | `COPYING` в upstream tarball и `/usr/share/licenses/libxext/COPYING` в образе; несколько разрешительных уведомлений, метаданные пакета `NOASSERTION` |
| libXrender | 0.9.12 | `COPYING` в upstream tarball и `/usr/share/licenses/libxrender/COPYING` в образе; метаданные пакета `NOASSERTION` |
| libXfixes | 6.0.2 | `COPYING` в upstream tarball и `/usr/share/licenses/libxfixes/COPYING` в образе; метаданные пакета `NOASSERTION` |
| libXrandr | 1.5.5 | `COPYING` в upstream tarball и `/usr/share/licenses/libxrandr/COPYING` в образе; метаданные пакета `NOASSERTION` |
| evilwm | 1.5 | уведомления о перераспространении в upstream `README` и `/usr/share/licenses/evilwm/README`; исторические условия aewm и 9wm, метаданные `NOASSERTION` |
| libffi | 3.5.2 | upstream `LICENSE` и `/usr/share/licenses/libffi/LICENSE` в образе; MIT |
| zlib | 1.3.2 | `LICENSE` в upstream tarball и `/usr/share/licenses/zlib/LICENSE` в пакете; Zlib |
| libpng | 1.6.58 | upstream `LICENSE` и `/usr/share/licenses/libpng/LICENSE` в образе; libpng-2.0 |
| Expat | 2.8.5 | upstream `COPYING` и `/usr/share/licenses/expat/COPYING` в образе; MIT |
| PCRE2 | 10.48 | upstream `LICENCE.md` и отдельная лицензия JIT-компилятора в `/usr/share/licenses/pcre2/`; BSD-3-Clause с исключением PCRE2 и дополнительным уведомлением |
| GLib/GObject/GIO | 2.84.4 | upstream `COPYING` и `LICENSES/` сохранены в `/usr/share/licenses/glib/`; несколько условий для библиотек и утилит, метаданные `NOASSERTION` |
| libxfce4util | 4.20.1 | upstream `COPYING` в `/usr/share/licenses/libxfce4util/COPYING`; библиотечный LGPL и GPL-код утилит, метаданные `NOASSERTION` |
| FreeType | 2.14.3 | upstream `LICENSE.TXT`, `FTL.TXT` и `GPLv2.TXT` сохранены в `/usr/share/licenses/freetype/`; выбор между FreeType License и GPLv2 или новее, метаданные `NOASSERTION` |
| Fontconfig | 2.17.1 | upstream `COPYING` в `/usr/share/licenses/fontconfig/COPYING`; несколько разрешительных уведомлений, метаданные `NOASSERTION` |
| DejaVu fonts | 2.37 | upstream `LICENSE` в `/usr/share/licenses/dejavu-fonts/LICENSE`; полные условия для шрифтов в этом файле, метаданные `NOASSERTION` |
| D-Bus | 1.16.2 | upstream `COPYING` и `LICENSES/` в `/usr/share/licenses/dbus/`; метаданные пакета `GPL-2.0-or-later`, при перераспространении учитывать также сохранённые AFL/MIT-уведомления |
| Cairo | 1.18.6 | upstream `COPYING`, `COPYING-LGPL-2.1` и `COPYING-MPL-1.1` сохранены в `/usr/share/licenses/cairo/`; альтернативные условия для библиотеки, метаданные `NOASSERTION` |
| libXi | 1.8.3 | upstream `COPYING` в `/usr/share/licenses/libxi/COPYING`; разрешительные уведомления X.Org, метаданные `NOASSERTION` |
| libXcursor | 1.2.3 | upstream `COPYING` в `/usr/share/licenses/libxcursor/COPYING`; разрешительные уведомления X.Org, метаданные `NOASSERTION` |
| libXinerama | 1.1.6 | upstream `COPYING` в `/usr/share/licenses/libxinerama/COPYING`; разрешительные уведомления X.Org, метаданные `NOASSERTION` |
| libXcomposite | 0.4.7 | upstream `COPYING` в `/usr/share/licenses/libxcomposite/COPYING`; разрешительные уведомления X.Org, метаданные `NOASSERTION` |
| libXdamage | 1.1.7 | upstream `COPYING` в `/usr/share/licenses/libxdamage/COPYING`; разрешительные уведомления X.Org, метаданные `NOASSERTION` |
| libXtst | 1.2.5 | upstream `COPYING` в `/usr/share/licenses/libxtst/COPYING`; разрешительные уведомления X.Org, метаданные `NOASSERTION` |
| AT-SPI2 core (ATK, AT-SPI, atk-bridge) | 2.58.9 | upstream `COPYING` в `/usr/share/licenses/at-spi2-core/COPYING`; LGPL-2.1-or-later |
| libepoxy | 1.5.10 | upstream `COPYING` в `/usr/share/licenses/libepoxy/COPYING`; MIT |
| FriBidi | 1.0.16 | upstream `COPYING` в `/usr/share/licenses/fribidi/COPYING`; LGPL-2.1-or-later |
| HarfBuzz | 12.3.0 | upstream `COPYING` в `/usr/share/licenses/harfbuzz/COPYING`; MIT и сохранённые уведомления |
| Pango | 1.56.4 | upstream `COPYING` в `/usr/share/licenses/pango/COPYING`; LGPL-2.1-or-later |
| GdkPixbuf | 2.44.8 | upstream `COPYING` в `/usr/share/licenses/gdk-pixbuf/COPYING`; LGPL-2.1-or-later |
| GTK3 | 3.24.52 | upstream `COPYING` в `/usr/share/licenses/gtk3/COPYING`; LGPL-2.1-or-later |
| libxkbfile | 1.2.0 | `COPYING` в upstream tarball и `/usr/share/licenses/libxkbfile/COPYING` в пакете; несколько разрешительных уведомлений, метаданные `NOASSERTION` |
| xkbcomp | 1.5.0 | `COPYING` в upstream tarball и `/usr/share/licenses/xkbcomp/COPYING` в пакете; несколько разрешительных уведомлений, метаданные `NOASSERTION` |
| xkeyboard-config | 2.48 | `COPYING` в upstream tarball и `/usr/share/licenses/xkeyboard-config/COPYING` в пакете; несколько разрешительных уведомлений, метаданные `NOASSERTION` |
| libfontenc | 1.1.9 | `COPYING` в upstream tarball и `/usr/share/licenses/libfontenc/COPYING` в пакете; несколько разрешительных уведомлений, метаданные `NOASSERTION` |
| libXfont2 | 2.0.9 | `COPYING` в upstream tarball и `/usr/share/licenses/libxfont2/COPYING` в пакете; несколько разрешительных уведомлений, метаданные `NOASSERTION` |
| font-misc-misc | 1.1.3 | `COPYING` в upstream tarball и `/usr/share/licenses/font-misc-misc/COPYING` в пакете; шрифты объявлены public domain, метаданные `NOASSERTION` |
| libxcvt | 0.1.3 | `COPYING` в upstream tarball и `/usr/share/licenses/libxcvt/COPYING` в пакете; несколько разрешительных уведомлений, метаданные `NOASSERTION` |
| libpciaccess | 0.19 | `COPYING` в upstream tarball и `/usr/share/licenses/libpciaccess/COPYING` в пакете; несколько разрешительных уведомлений, метаданные `NOASSERTION` |
| libdrm | 2.4.134 | уведомления в upstream `meson.build` и `xf86drm.c`, сохранённые в `/usr/share/licenses/libdrm/` в пакете; метаданные `NOASSERTION` |
| libsha1 | 0.3 | `COPYING` в upstream archive и `/usr/share/licenses/libsha1/COPYING` в пакете; разрешительные условия или GPL-альтернатива, метаданные `NOASSERTION` |
| xorg-server | 21.1.24 | `COPYING` в upstream tarball и `/usr/share/licenses/xorg-server/COPYING` в образе; несколько разрешительных уведомлений, метаданные `NOASSERTION` |
| libevdev | 1.13.7 | `COPYING` в upstream tarball и `/usr/share/licenses/libevdev/COPYING` в образе; условия указаны в полном уведомлении пакета |
| mtdev | 1.1.7 | `COPYING` в upstream tarball и `/usr/share/licenses/mtdev/COPYING` в образе; MIT |
| xf86-input-evdev | 2.11.0 | `COPYING` в upstream tarball и `/usr/share/licenses/xf86-input-evdev/COPYING` в образе; несколько разрешительных уведомлений, метаданные `NOASSERTION` |
| Meson (только на хосте) | 1.10.1 | `COPYING` в upstream tarball; Apache-2.0 |
| xcb-proto (только на хосте) | 1.17.0 | `COPYING` в upstream tarball; разрешительная лицензия в стиле MIT |
| pkgconf (только на хосте) | 2.5.1 | `COPYING` в upstream tarball; ISC |
| bdftopcf (только на хосте) | 1.1.2 | `COPYING` в проверенном upstream tarball; разрешительные уведомления X.Org, инструмент не входит в образ |
| gperf (только на хосте) | 3.3 | `COPYING` в upstream tarball; сборочный инструмент Fontconfig, не входит в образ |

Версии Linux/BusyBox/musl/TinyCC и URL находятся в `configs/sources.sh`;
Pixman, компоненты X11/Xorg, шрифтовой и GTK/Xfce-зависимый слой, а также
инструменты сборки закреплены в `recipes/`.
Извлечённые исходники доступны в `build/sources/`. Host GCC/Make/QEMU не
входят в образ; TinyCC входит. Linux UAPI headers создаются из закреплённого
исходного дерева Linux и имеют условия из его `LICENSES/`.

Бинарные образы не публикуются в Git. Live ISO может быть получен
как ограниченный по сроку хранения артефакт ручной сборки GitHub Actions.
До публичного распространения бинарников нужно подготовить комплект
соответствующих исходников, конфигураций и уведомлений о лицензиях.
Эта таблица не заменяет upstream license files.

Лицензия собственных файлов NekoOS пока не выбрана владельцем проекта;
лицензия Linux автоматически на весь репозиторий не назначается.
