# Графика, видео и игры

[Каталог исследования](README.md) · [Очередь разработки](../tasks.md)

Исследование от 30 декабря 2026 года. Для каждого проекта зафиксирована
прочитанная ревизия с датой коммита. Это исходники для сравнения.
Версии в подписанном срезе Arch могут отличаться. Указана лицензия
проекта или конкретного файла. Перед включением в поставку нужна
[проверка зависимостей и условий распространения](../licenses.md).
Тесты в этом обзоре изучены по коду. Ссылки на успешные задания CI
относятся к чужим стендам. Новых запусков в NekoOS не было.

**Первый опыт на ноутбуке** — взять существующую
[сцену №69](../graphics-frames.md), сравнить автоматический выбор и PRIME
и установить, на каком GPU действительно выполнена работа. Изменять
настройки рабочего стола и подключать игровой композитор для этого не нужно.
[Очередь](../tasks.md) остаётся прежней.

| Стенд | Что уже известно | Что ещё нужно доказать |
| --- | --- | --- |
| QEMU и VirtualBox | В QEMU проверены OpenGL и Vulkan x86 и x86_64 на CPU, в Preview — [интерфейс и отчёт](../virtualbox.md). | Виртуальная карта и llvmpipe не дают результата для Intel или NVIDIA на ноутбуке. |
| Windows и WSL2 | [Известны коды](../graphics.md) Intel `8086:9a68` и GeForce RTX 3050 Mobile `10de:25a2`. В [WSL](../video.md) проверялись NVDEC и NVENC через драйвер Windows. | Путь дисплея, PRIME, Linux-драйвер, сон и вывод кадров на матрицу остаются открытыми. |
| Физическая NekoOS | Имеется план испытания. | Установить схему подключения дисплеев, проверить ускорение в обеих разрядностях, затем повторить после обновления и возврата. Запись USB и перезагрузка требуют отдельного согласования. |

## Выбор драйвера

[№67](https://github.com/Kuislij/NekoOS/issues/67) закрыта в пределах
проверенного подбора. Для [№68](https://github.com/Kuislij/NekoOS/issues/68)
полезна **адаптация правил** при сохранении [своей проверки поколений](../driver-update.md).

**CachyOS chwd** · [15.12.2026](https://github.com/CachyOS/chwd/commit/5ef1c2a6f11b5055dac84dab40a71de91e8c1c86) · [GPL-3.0-only, Rust, TOML, libpci и libusb](https://github.com/CachyOS/chwd/blob/5ef1c2a6f11b5055dac84dab40a71de91e8c1c86/Cargo.toml).
В [алгоритме выбора](https://github.com/CachyOS/chwd/blob/5ef1c2a6f11b5055dac84dab40a71de91e8c1c86/src/data.rs#L507-L535) ищется общий профиль
для устройств конфликтующей группы. Если общего профиля нет, часть устройств
может быть пропущена. В [тестах](https://github.com/CachyOS/chwd/blob/5ef1c2a6f11b5055dac84dab40a71de91e8c1c86/src/data.rs#L1175-L1217) разобраны
одна карта и общая ветка драйвера. [Профиль NVIDIA](https://github.com/CachyOS/chwd/blob/5ef1c2a6f11b5055dac84dab40a71de91e8c1c86/profiles/pci/graphic_drivers/profiles.toml#L19-L68)
опирается на пакеты ядер CachyOS, форму корпуса и исполняемые действия.
[Помощник Lua](https://github.com/CachyOS/chwd/blob/5ef1c2a6f11b5055dac84dab40a71de91e8c1c86/scripts/chwd#L124-L158) сам вызывает pacman.
Такой установщик в работающую NekoOS переносить не стоит.

Предложение для №68 — показывать, какие именно устройства и требования
к библиотекам учитывает каждое правило. Для двух несовместимых карт вывести
конфликт до переключения. Пропуск обязательной карты должен отменять активацию.
На копии проверить подписи, согласованность ядра, модуля, прошивки,
initramfs и библиотек x86 и x86_64. После старта подтвердить рабочий
дисплей и требуемую отрисовку. При потере обязательного ускорения нужен
один возврат к предыдущему поколению с текущим HOME. Отдельно проверить
доступность прежней загрузочной записи без внешнего управляющего процесса.

## Проверка ускорения

В [№69](https://github.com/Kuislij/NekoOS/issues/69) есть конкретный
риск неверной диагностики. [Проба NekoOS](../../arch/graphics/scene/gpu.rs)
определяет ускорение OpenGL через текущий GLX-контекст и
`GLX_MESA_query_renderer`. Если запрос недоступен, она может вернуть
`unknown`. Это отдельный исход. Из него нельзя заключить, что работает CPU.
В Vulkan проба читает выбранное SDL физическое устройство.
[Счётчики DRM](https://docs.kernel.org/gpu/drm-usage-stats.html)
могут отсутствовать. Для NVIDIA дополнительно оценить
[телеметрию по процессам](https://docs.nvidia.com/deploy/nvidia-smi/),
если её поддерживает данная GeForce. Сопоставлять процесс сцены,
устройство и интервалы нагрузки. Неподдерживаемые измерения оставлять
пустыми. Строка с моделью GPU сама по себе успеха не доказывает.

**Khronos Vulkan-Tools** · [21.12.2026](https://github.com/KhronosGroup/Vulkan-Tools/commit/4eb1dfe850835bfef494592cea78b4c2da700ef9) · [Apache-2.0](https://github.com/KhronosGroup/Vulkan-Tools/blob/4eb1dfe850835bfef494592cea78b4c2da700ef9/LICENSE.txt).
Для быстрой диагностики достаточно готовой утилиты. В
[сводке vulkaninfo](https://github.com/KhronosGroup/Vulkan-Tools/blob/4eb1dfe850835bfef494592cea78b4c2da700ef9/vulkaninfo/vulkaninfo.cpp#L1171-L1196)
видны устройства, API и версии драйвера. Брать только нужные поля,
исключать UUID. [Сборка](https://github.com/KhronosGroup/Vulkan-Tools/blob/4eb1dfe850835bfef494592cea78b4c2da700ef9/CMakeLists.txt#L59-L61) использует
Vulkan-Headers и Vulkan-Loader. Есть [тесты режимов показа на имитации драйвера](https://github.com/KhronosGroup/Vulkan-Tools/blob/4eb1dfe850835bfef494592cea78b4c2da700ef9/tests/icd/mock_icd_tests.cpp#L247-L289).
Доступность карты в списке отделять от её фактического выбора программой.

**Khronos VK-GL-CTS** · [18.12.2026](https://github.com/KhronosGroup/VK-GL-CTS/commit/6343a79c01cdd888ac292a9288dc8daaa1dac210) · [Apache-2.0](https://github.com/KhronosGroup/VK-GL-CTS/blob/6343a79c01cdd888ac292a9288dc8daaa1dac210/LICENSE).
Потребуются отдельный стенд, [цели CMake](https://github.com/KhronosGroup/VK-GL-CTS/blob/6343a79c01cdd888ac292a9288dc8daaa1dac210/README.md#L36-L63) и
[зависимости](https://github.com/KhronosGroup/VK-GL-CTS/blob/6343a79c01cdd888ac292a9288dc8daaa1dac210/external/fetch_sources.py#L459-L492), включая
glslang и SPIRV-Tools. При сбое после изменения
размера окна выборочно проверить [Vulkan WSI resize](https://github.com/KhronosGroup/VK-GL-CTS/blob/6343a79c01cdd888ac292a9288dc8daaa1dac210/external/vulkancts/modules/vulkan/wsi/vktWsiSwapchainTests.cpp#L3140-L3149),
при расхождении цветов — [OpenGL read pixels с отображённым буфером](https://github.com/KhronosGroup/VK-GL-CTS/blob/6343a79c01cdd888ac292a9288dc8daaa1dac210/external/openglcts/modules/gl/gl4cBufferStorageTests.cpp#L2803-L2813).
Первый случай регистрируется условно в зависимости от платформы.
Сверить список случаев конкретной сборки, разрядность, устройство и WSI.
Сохранить имя теста и журнал QPA, различать пропуск, отсутствие возможности
и ошибку. Не включать полный комплект в Live. Такая выборка помогает
локализовать сбой, но не даёт сертификации Khronos.

### Как увидеть работу Intel Xe в №69

У [i915 в Linux 7.2](https://github.com/torvalds/linux/blob/v7.2/drivers/gpu/drm/i915/i915_drm_client.c)
клиент сообщает время работы движка в наносекундах. Для
[драйвера xe](https://github.com/torvalds/linux/blob/v7.2/drivers/gpu/drm/xe/xe_drm_client.c#L56-L73)
тот же источник данных даёт пару счётчиков в тактах GPU. Старая
проба пропускала такую активность даже при правильном PCI-адресе.

В [пробе](../../arch/graphics/scene/usage.rs) используем
[штатный интерфейс DRM](https://docs.kernel.org/gpu/drm-usage-stats.html)
через `/proc/self/fdinfo`. Это позволяет читать данные сцены без
доступа к другим процессам, повышения прав и новой зависимости в Live.
Для одного клиента сравниваем разности `drm-cycles-rcs` и
`drm-total-cycles-rcs` на неизменном устройстве. По умолчанию у RCS
один движок. Если драйвер сообщает ёмкость, она должна быть положительной
и одинаковой в обоих отсчётах. Работа копировщика, вычислительных блоков
и видеодекодера сама по себе не подтверждает отрисовку сцены.

Реализация на Rust написана по описанию интерфейса. Исходники ядра,
его модули и код сторонних утилит в проект не переносили.
[Проверки](../validation-xe-2027-01-02.md) разделяют модель данных Xe,
выполнение в VM, WSL и будущий опыт на физическом GPU.

### Оконный Vulkan в NekoOS через WSL2

[Venus](https://docs.mesa3d.org/drivers/venus.html) из Mesa передаёт команды Vulkan.
В [QEMU](https://www.qemu.org/docs/master/system/devices/virtio/virtio-gpu.html)
для этого используется virtio-gpu с blob и hostmem. В №69 обычный VirGL
обслуживает OpenGL, а для Vulkan в том профиле доступен CPU. Отдельно
[проверили запросы видимости через Venus](../validation-venus-2026-12-31.md).
Запросы проходили в памяти на Intel и RTX, создание окна завершалось ошибкой.

В исходном пакете virglrenderer 1.2.0-2ubuntu2
[обработчик выделения памяти](https://gitlab.freedesktop.org/virgl/virglrenderer/-/blob/1.2.0/src/venus/vkr_device_memory.c#L267)
по умолчанию требует экспортируемое выделение даже для обычной локальной
памяти, видимой CPU. В [DZN 26.2.3](https://gitlab.freedesktop.org/mesa/mesa/-/blob/mesa-26.2.3/src/microsoft/vulkan/dzn_device.c#L2739)
такой экспорт требует D3D12_HEAP_FLAG_SHARED с ограничениями на отображение
CPU. С одним и тем же адаптером обычная пересылка возвращала
`VK_ERROR_OUT_OF_DEVICE_MEMORY`. Отдельно проверили выбор программного
пути вывода WSI. Он не исправил выделение буферов.

[Эксперимент](../../tests/fixtures/venus/renderer/README.md) сохраняет
гостевой драйвер из Arch, протокол, проверку данных и изоляцию процесса.
В приватном сервере рендеринга сравниваем передачу через memfd в обе стороны
с пропуском обратного копирования для буферов, которые GPU только читает.
Привязка изображения, флаги расширений или возможная запись в любой участок
требуют полного обратного копирования. Цена подхода — дополнительная память,
копирование и ожидание очереди. Он годится для проверки одиночной очереди
с синхронной отправкой. Перед расширением на игровые нагрузки нужно
проверить параллелизм и синхронизацию буферов. Основной путь на ноутбуке —
штатные Linux-драйверы и [проверка с Live GPU](../live-gpu.md).

## Гибридная графика

Для маршрута изображения в №69 используем [готовый интерфейс Linux DRM
7.2](https://github.com/torvalds/linux/blob/v7.2/drivers/gpu/drm/drm_sysfs.c#L211-L246)
и [X.Org xrandr](https://gitlab.freedesktop.org/xorg/app/xrandr/-/tree/xrandr-1.5.4)
из пакета `xorg-xrandr 1.5.4-1`. [Проба на Rust](../../arch/graphics/outputs.rs)
читает `status`, `enabled` и `dpms`. Нужны одновременно подключённый разъём,
назначенный энкодер и питание On. Обход связей DRM и PCI учитывает virtio.
Устройства с одинаковым PCI-кодом модели не различаем по порядку. Сохраняем
тип экрана, состояние, код модели и драйвер. Адрес шины, EDID и серийные
номера в JSON не попадают. Смена данных между сериями отменяет сравнение.

Чтение sysfs работает без прав администратора, обращения к EDID, смены
видеорежима и новых зависимостей. В отдельной VM проверяем список активных
мониторов командой `xrandr --listactivemonitors` и пиксели в окне. Данные DRM
сами по себе не доказывают, что на матрице видна картинка. Код ядра и
xrandr не копировали. Сохраняются штатные пакеты linux и xorg-xrandr с их
лицензиями. Для возврата остаются прежний образ и его проверка отчётов.

**Arch nvidia-prime** · [13.05.2026](https://gitlab.archlinux.org/archlinux/packaging/packages/nvidia-prime/-/commit/3a4c0d80f146aed0f2f94f748c9a3a1a06752bf6) · [0BSD](https://gitlab.archlinux.org/archlinux/packaging/packages/nvidia-prime/-/blob/3a4c0d80f146aed0f2f94f748c9a3a1a06752bf6/LICENSE).
В [PKGBUILD](https://gitlab.archlinux.org/archlinux/packaging/packages/nvidia-prime/-/blob/3a4c0d80f146aed0f2f94f748c9a3a1a06752bf6/PKGBUILD) указаны Bash и nvidia-utils.
[prime-run](https://gitlab.archlinux.org/archlinux/packaging/packages/nvidia-prime/-/blob/3a4c0d80f146aed0f2f94f748c9a3a1a06752bf6/prime-run) задаёт параметры NVIDIA только дочерней
команде, включая ограничение видимости Vulkan. Пакет уже предусмотрен
[планом NekoOS](../graphics.md). Это первый кандидат для сравнения со
штатным запуском. В проверенном дереве пакета отдельной серии тестов нет.
Сверить настройки с [руководством ветки 615.71.09](https://download.nvidia.com/XFree86/Linux-x86_64/615.71.09/README/primerenderoffload.html)
или с веткой фактически установленного драйвера.

**switcheroo-control** · [26.05.2026](https://gitlab.freedesktop.org/hadess/switcheroo-control/-/commit/78f973615284c4447c60a8ff6fbc70bd44c19f4f) · [GPL-3.0-or-later, GLib, GIO, GUdev, опционально libdrm](https://gitlab.freedesktop.org/hadess/switcheroo-control/-/blob/78f973615284c4447c60a8ff6fbc70bd44c19f4f/meson.build).
Для [№70](https://github.com/Kuislij/NekoOS/issues/70) оценить адаптер
к D-Bus. Служба [различает NVIDIA и Mesa](https://gitlab.freedesktop.org/hadess/switcheroo-control/-/blob/78f973615284c4447c60a8ff6fbc70bd44c19f4f/src/switcheroo-control.c#L281-308),
а [switcherooctl](https://gitlab.freedesktop.org/hadess/switcheroo-control/-/blob/78f973615284c4447c60a8ff6fbc70bd44c19f4f/src/switcherooctl.in#L60-66) передаёт переменные
запускаемой программе. В коде оговорено ограничение при нескольких NVIDIA.
Есть [проверки двух GPU и горячего подключения](https://gitlab.freedesktop.org/hadess/switcheroo-control/-/blob/78f973615284c4447c60a8ff6fbc70bd44c19f4f/tests/integration-test.py#L460-518)
и [успешное задание GitLab](https://gitlab.freedesktop.org/hadess/switcheroo-control/-/jobs/100782445).
Оценить пользу дополнительной службы после простого опыта с prime-run.

Для №69 сохранить четыре сочетания API и разрядности для каждого
доступного режима. Независимо записать карту вывода и карту рендеринга.
В Live заранее различать отсутствие загрузчика i686 и отсутствие probe32.
В качестве отрицательного контроля на копии воспроизвести недоступность
одной 32-битной библиотеки и переход на программный рендеринг. В отчёте
должно быть видно, где не стартовало приложение, а где CPU выдал кадры.
Сопоставить результаты до смены драйвера, после обновления и после возврата.

Для [проверки окна](../validation-game-window-2027-01-02.md) использованы
уже установленные `libxcb 1.17.0-1` (MIT), `xorgproto 2025.1-1`
и готовый `nvidia-prime 1.0-6`. Проверили `resproto.txt`, `presentproto.txt`,
`damageproto.txt` из `/usr/share/doc/xorgproto` и сигнатуры
`/usr/include/xcb/{xcb,res,present,damage}.h`.
[Ресурс XRes](https://www.x.org/releases/current/doc/resourceproto/resproto.txt)
позволяет получить локальный процесс даже без свойства `_NET_WM_PID`.
[Damage](https://www.x.org/releases/current/doc/damageproto/damageproto.txt)
показывает изменения области. Для показов нужен отдельный поток
PresentCompleteNotify. Считаем только события pixmap своего наблюдателя
без Skip, повтора UST или синтетического флага.
Независимая сверка в QA проходит через `libxres 1.2.3-1` и `libx11 1.8.13-1`.
Зависимости и лицензии остаются в штатных пакетах Arch. Код сторонних
проектов не копировался. Нового фонового процесса нет.

[Параметры запуска в Steam](https://github.com/ValveSoftware/Proton#runtime-config-options)
сверяем на процессе окна. Сигнал драйвера проверяем через
[DRM fdinfo](https://docs.kernel.org/gpu/drm-usage-stats.html) и доступную
[NVML](https://docs.nvidia.com/deploy/nvml-api/group__nvmlDeviceQueries.html).
У снимка активности есть ограничения. Окно и игровой рендерер могут
принадлежать разным процессам. Даже совпавшие AppID и запрос PRIME
не подтверждают выполнение кадра на запрошенной карте. Сторонний
оверлей и модификация профиля Steam для этой проверки не требуются.

В №70 проверить выбор для **конкретной игры** при уже работающем Steam,
включая запущенное через Proton приложение. Проверить сохранение выбора
после перезапуска, возврат к автоматическому режиму, отсутствие дискретной
карты, внешний монитор, отключение кабеля, сон и пробуждение с открытым
документом. Для замера простоя завершить наблюдатели и перепроверить
результат без постоянного опроса GPU.

## Видео

В [№71](https://github.com/Kuislij/NekoOS/issues/71) разделить четыре
факта — поддерживаемый профиль, выбранный приложением декодер, реальная
активность блока GPU и воспроизведение без потери кадров или звука.

**Окно mpv 0.41.0** · [Результат 2 января](../video.md#возврат-nvdec-в-окне-wsl2).
Существующий пакет Arch `mpv 1:0.41.0-6`
([GPL-2.0-or-later и LGPL-2.1-or-later](https://github.com/mpv-player/mpv/blob/v0.41.0/Copyright))
уже сообщает [выбранный декодер](https://github.com/mpv-player/mpv/blob/v0.41.0/DOCS/man/input.rst#L2427-L2430)
через IPC. [nvdec-copy](https://github.com/mpv-player/mpv/blob/v0.41.0/DOCS/man/options.rst#L1207)
возвращает кадры в память, поэтому [программный X11](https://github.com/mpv-player/mpv/blob/v0.41.0/DOCS/man/vo.rst#L105)
позволяет отдельно проверить картинку независимо от ускорения 3D.
Взяли действующие FFmpeg, x264, mpv, bubblewrap, Xvfb и наблюдение за
аппаратным декодером. Отдельный декодер или новый пакет в образе не нужны.
Внешний проприетарный драйвер Windows уже доступен через WSL.
[Удержание и освобождение контекста](https://docs.nvidia.com/cuda/cuda-driver-api/cuda_driver_api/group__CUDA__PRIMARY__CTX.html)
ограничены одноразовым стендом. Исходники и библиотеки сторонних проектов
не переносились. Обычная проверка CPU обходится без этого доступа.

**Intel libva-utils** · [11.12.2026](https://github.com/intel/libva-utils/commit/6a47d74228b470bfff0dc2b7c2d16a4b5d563b9b) · [MIT](https://github.com/intel/libva-utils/blob/6a47d74228b470bfff0dc2b7c2d16a4b5d563b9b/COPYING).
[Сборка](https://github.com/intel/libva-utils/blob/6a47d74228b470bfff0dc2b7c2d16a4b5d563b9b/meson.build) зависит от libva и выбранных интерфейсов
DRM, X11 или Wayland. [vainfo](https://github.com/intel/libva-utils/blob/6a47d74228b470bfff0dc2b7c2d16a4b5d563b9b/vainfo/vainfo.c#L523-L569) запрашивает
профили и точки входа. Есть [тест согласованности списка](https://github.com/intel/libva-utils/blob/6a47d74228b470bfff0dc2b7c2d16a4b5d563b9b/test/test_va_api_query_config.cpp#L36-L72).
Готовую утилиту использовать для начальной диагностики по каждому узлу DRM.
Воспроизведение нужно подтвердить отдельным действием.

**elFarto nvidia-vaapi-driver** · [27.12.2026](https://github.com/elFarto/nvidia-vaapi-driver/commit/c5733e1bfee3196a030acf4db25029d790852b84) · [MIT](https://github.com/elFarto/nvidia-vaapi-driver/blob/c5733e1bfee3196a030acf4db25029d790852b84/COPYING).
В [Meson](https://github.com/elFarto/nvidia-vaapi-driver/blob/c5733e1bfee3196a030acf4db25029d790852b84/meson.build#L18-L27) указаны EGL, ffnvcodec, libdrm и libva.
Реализованы [вход декодирования VLD](https://github.com/elFarto/nvidia-vaapi-driver/blob/c5733e1bfee3196a030acf4db25029d790852b84/src/vabackend.c#L1069-L1100)
и [передача в NVDEC](https://github.com/elFarto/nvidia-vaapi-driver/blob/c5733e1bfee3196a030acf4db25029d790852b84/src/vabackend.c#L3588-L3619).
NVENC проверять отдельно. Для быстрого заимствования подходит
[метод сравнения H.264 по узлам DRM](https://github.com/elFarto/nvidia-vaapi-driver/blob/c5733e1bfee3196a030acf4db25029d790852b84/tests/test_render_node_selection.sh#L43-L88)
с проверкой количества кадров и их содержимого относительно декодирования на CPU.

[Инструкция проекта](https://github.com/elFarto/nvidia-vaapi-driver/blob/c5733e1bfee3196a030acf4db25029d790852b84/README.md#L132-L152) для Firefox предусматривает
отключение изоляции процесса RDD. **Этот вариант исключён.**
[Прямой доступ к драйверу](https://github.com/elFarto/nvidia-vaapi-driver/blob/c5733e1bfee3196a030acf4db25029d790852b84/README.md#L178-L187) также обозначен
как экспериментальный. Вначале оценить mpv с прямым NVDEC, затем Firefox
со штатной защитой и доступным безопасным путём, включая встроенный GPU.
Если путь недоступен, показывать причину и программное декодирование.
На том же ролике из [№71](../video.md) проверить восемь сигналов, паузу,
перемотку, повтор после смены драйвера и профиль с ожидаемым переходом на CPU.
Сохранить случай с пропуском вспышки при быстром старте Firefox в QEMU.

## Steam и Proton

### Что применили в №65

В [личном профиле](../steam.md) используем готовый
[Steam для Linux из Arch](https://archlinux.org/packages/multilib/x86_64/steam/)
1.0.0.87-3 и отдельное хранилище HOME. [Требования Valve](https://github.com/ValveSoftware/steam-for-linux#hardware-and-software-requirements)
дают исходные проверки процессора, диска и графики двух разрядностей.
Их прохождение не означает официальную поддержку NekoOS компанией Valve.
[Обёртка Flatpak](https://github.com/flathub/com.valvesoftware.Steam)
потребовала бы отдельной проверки расширений графики, разрешений
и доступа к библиотеке. Взяли уже проверенные пакеты multilib для
согласованного снимка. Ничего из клиента и игр не встраиваем в Live.

Два загрузчика используют [общий адаптер](../../games/airootfs/usr/local/lib/nekoos/apps/client_catalog.py)
существующего центра. Для Discord использован
[официальный пакет Arch extra](https://archlinux.org/packages/extra/x86_64/discord/)
с [клиентом для Linux](https://discord.com/download). Проверки целостности
и версии относятся к пакету загрузчика. Файлы клиента в HOME обновляются
самим поставщиком. [Условия и полный состав](../licenses.md#личный-игровой-профиль).

Для [чтения манифеста](../../games/airootfs/usr/local/lib/nekoos/apps/game_sources.py)
использован [vdf 4.0](https://github.com/solsticegamestudios/vdf/tree/v4.0)
из подписанного пакета Arch. Оба модуля и текст лицензии совпали с тегом
по Git blob ID. В [тестах upstream](https://github.com/solsticegamestudios/vdf/blob/v4.0/tests/test_vdf.py)
есть объединение повторных ключей. Для запроса от одного AppID отключаем
объединение и отклоняем дубликат через собственный словарь. Манифест
могут создавать и инструменты. Название, AppID и BuildID не доказывают
наличие запускаемой игры или выбор операционной системы.

Для [проверки места](../validation-steam-space-2027-01-02.md)
читаем только регистрацию библиотек тем же vdf. Предложение считать
объём обновления по размеру загрузки отвергли. По описанию
[Valve SteamPipe](https://partner.steamgames.com/doc/sdk/uploading)
даже небольшая загрузка может сопровождаться полной записью изменённого
архива рядом со старым. Пользователь вводит требование к диску из Steam.
Стандартный [os.fstatvfs](https://docs.python.org/3/library/os.html#os.fstatvfs)
даёт доступные обычному пользователю блоки, их размер и флаги тома по
проверенному дескриптору. Сравнение ничего не резервирует. Повторно
сверяем открытую папку перед показом. Дополнительные службы, расширения
Steam и новые зависимости не понадобились.

По прямому запросу пользователя [ответ магазина для AppID 620](https://store.steampowered.com/api/appdetails?appids=620&filters=basic,platforms)
сверяется с ID, типом game и двумя логическими полями platforms.
30 декабря при проверке из WSL магазин указал две платформы для
[Portal 2](https://store.steampowered.com/app/620/) и Windows для
[AppID 292030](https://store.steampowered.com/app/292030/). Обе игры
не устанавливали. На стабильность публичного адреса appdetails
не полагаемся. При изменении схемы, редиректе или отказе сети остаются
страница магазина, ручной выбор и локальные сведения. [Критерии Valve
для Steam Deck](https://partner.steamgames.com/doc/steamhardware/compat)
подсказывают, какие действия проверить. Внешние оценки не записываются
как испытание NekoOS.

### Как читаем кадры

Готовый [MangoHud 0.8.4](https://github.com/flightlessmango/MangoHud/tree/v0.8.4)
обеспечивает запись, её запуск по клавише и сбор метрик. Сверены
[заголовок и время в наносекундах](https://github.com/flightlessmango/MangoHud/blob/v0.8.4/src/logging.cpp#L185-L232),
[время кадра и память процесса](https://github.com/flightlessmango/MangoHud/blob/v0.8.4/src/overlay.cpp)
и [параметры](https://github.com/flightlessmango/MangoHud/blob/v0.8.4/README.md#fps-logging).
[Анализатор NekoOS](../../games/frame_log.rs) получает до 16 МиБ через stdin.
Нужны фиксированная схема, до 120 000 кадров, возрастающее время,
от 120 отсчётов за 30 секунд и расхождение суммы интервалов с часами
журнала до 3 %. Для этой сверки исключается первый интервал. Нулевые
показания памяти считаются отсутствием данных. Программный рендерер
отбраковывается по признакам в заголовке. Отсутствие такого названия
не доказывает ускорение. Потребуются сведения о процессе в №69 и №70.

Для [сравнения](../../games/airootfs/usr/local/lib/nekoos/apps/game_choice.py)
используем до трёх записей на вариант. Пользователь подтверждает условия
и указывает обе версии среды. Один и тот же журнал не принимается дважды.
Нужны одинаковый BuildID и описание сцены, совпадение отпечатка системного
заголовка, длительность в пределах 10 %. Сводка показывает медианы
и пиковую память. Порог преимущества применяется только при непересекающихся
сериях от двух повторов. Для времени кадра P95 и P99 берём 10 %, для
среднего FPS 5 %, для редких кадров свыше 50 мс 10 % плюс два в минуту,
для памяти 20 % плюс 0,25 ГиБ. Это осторожные настройки подсказки NekoOS.
У них нет статуса отраслевого стандарта или статистической гарантии.
При конфликте показателей остаётся ручной выбор. При равной пригодности
предпочитаем Linux. Записи пользователя не изменяют настройки Steam.

При [проверке импорта 2 января](../validation-steam-frame-import-2027-01-02.md)
учли различия между [записью имени OpenGL](https://github.com/flightlessmango/MangoHud/blob/v0.8.4/src/gl/gl_hud.cpp#L143)
и [названием Vulkan-устройства](https://github.com/flightlessmango/MangoHud/blob/v0.8.4/src/vulkan.cpp#L1796).
[Строка системы](https://github.com/flightlessmango/MangoHud/blob/v0.8.4/src/logging.cpp#L184-L185)
содержит значения через запятую без экранирования. Явные признаки
программной и виртуальной отрисовки ищем по всей строке. Если поле GPU
нельзя однозначно выделить или оно пустое, оценку скорости откладываем.
В имени виртуального устройства может присутствовать название карты хоста.
В новых отпечатках уравниваем окончания строк LF и CRLF, сохраняя
сверку с прежними отпечатками. Эти правила не меняют данные Steam
и не подменяют показания счётчиков процесса.

### Что проверяют утилиты Valve

**Steam Runtime Tools** · [08.12.2026](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/commit/3d11181379157a01ea179791be1602264ab25a12) · [LGPL-2.1-or-later для проекта, отдельные файлы MIT, Zlib и Apache-2.0](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/3d11181379157a01ea179791be1602264ab25a12/COPYING).
[Зависимости](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/3d11181379157a01ea179791be1602264ab25a12/meson.build#L290-330) включают GLib, GIO и JSON-GLib,
графические проверки зависят от состава сборки. Быстрый выигрыш —
сопоставить результаты NekoOS и [отчёта по архитектурам](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/3d11181379157a01ea179791be1602264ab25a12/bin/system-info.c#L1390-1412)
в среде запуска конкретной игры. Для каждой архитектуры сохранить
[рендерер, версию, коды и причины отказа](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/3d11181379157a01ea179791be1602264ab25a12/bin/system-info.c#L281-358).
Полный отчёт содержит в том числе переменные среды. Публиковать только
заранее выбранные технические поля. В [тестах графики](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/3d11181379157a01ea179791be1602264ab25a12/tests/graphics.c#L5148-5184)
разобраны разные ответы вспомогательных процессов. Подтверждён
[успешный тест в Arch Linux](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/jobs/3742638).

**Valve Steam Runtime** · [28.09.2026](https://github.com/ValveSoftware/steam-runtime/commit/8cb6d88c6c4467e76a1176d4815f6dac0eb9cd24) · [MIT для скриптов и документации Valve, отдельные лицензии пакетов](https://github.com/ValveSoftware/steam-runtime/blob/8cb6d88c6c4467e76a1176d4815f6dac0eb9cd24/COPYING).
[Сборщик](https://github.com/ValveSoftware/steam-runtime/blob/8cb6d88c6c4467e76a1176d4815f6dac0eb9cd24/build-runtime.py) использует Python, python-debian и dpkg-deb.
Есть [проверка чтения манифестов](https://github.com/ValveSoftware/steam-runtime/blob/8cb6d88c6c4467e76a1176d4815f6dac0eb9cd24/tests/read-manifests.py).
Использовать [описание вариантов среды](https://github.com/ValveSoftware/steam-runtime/blob/8cb6d88c6c4467e76a1176d4815f6dac0eb9cd24/README.md#L29-L75) и
[методику диагностики](https://github.com/ValveSoftware/steam-runtime/blob/8cb6d88c6c4467e76a1176d4815f6dac0eb9cd24/doc/reporting-steamlinuxruntime-bugs.md).
Не собирать второй Steam Runtime и не предполагать одну версию контейнера
для всех игр. Зафиксировать фактическую связку игры, среды и Proton.

- [№65](https://github.com/Kuislij/NekoOS/issues/65). На сохраняемом профиле
  проверить клиент без root и одну Linux-игру. Учесть место для обеих
  архитектур и кэшей, прерывание загрузки, повторный вход и удаление игры.
  Не публиковать аккаунт, пути профиля или коды входа.
- [№66](https://github.com/Kuislij/NekoOS/issues/66). Для двух Windows-игр
  разных поколений Direct3D сохранить AppID, BuildID, подтверждение Windows-депо,
  версию Proton, GPU и условия питания. Запускать через «Играть». Проверить
  управление, звук, полный экран, Alt+Tab и загрузку сохранения после
  повторного входа. Учитывать политику издателя и сетевые ограничения.
  Исключить обход DRM и античитов.

**umu-launcher** · [29.12.2026](https://github.com/Open-Wine-Components/umu-launcher/commit/abb308d92fa4c4bdb6ba55f3ef346082fd35f454) · [GPLv3](https://github.com/Open-Wine-Components/umu-launcher/blob/abb308d92fa4c4bdb6ba55f3ef346082fd35f454/LICENSE).
[Python ≥ 3.10, python-xlib и urllib3](https://github.com/Open-Wine-Components/umu-launcher/blob/abb308d92fa4c4bdb6ba55f3ef346082fd35f454/pyproject.toml#L39-L67).
Кандидат для отдельного запуска через Proton **вне Steam**.
[Выбор префикса и Proton](https://github.com/Open-Wine-Components/umu-launcher/blob/abb308d92fa4c4bdb6ba55f3ef346082fd35f454/umu/umu_run.py#L133-L182) может привести
к общей папке по умолчанию или автоматической загрузке. Даже при запрете
обновлений [первичная подготовка среды](https://github.com/Open-Wine-Components/umu-launcher/blob/abb308d92fa4c4bdb6ba55f3ef346082fd35f454/umu/umu_runtime.py#L249-L298)
может потребовать сети. В [проверке offline](https://github.com/Open-Wine-Components/umu-launcher/blob/abb308d92fa4c4bdb6ba55f3ef346082fd35f454/tests/test_offline.sh#L28-L38)
авторы отмечают код 127 и проверяют наличие записей журнала.
Для NekoOS требовать отдельный профиль каждой установки, подтверждённую
поставку закреплённых версий, восстановление после обрыва и реальную
загрузку сохранения без сети там, где игра её поддерживает.
Этот опыт учитывать отдельно от №66 и [независимой подсистемы №92–93](../windows-native-plan.md).

## Окно игры

**Valve Gamescope** · [22.12.2026](https://github.com/ValveSoftware/gamescope/commit/7b1e43e0d713808195b561b1544a9c37ad6ad2a0) · [BSD-2-Clause, отдельные части BSD-3-Clause и MIT](https://github.com/ValveSoftware/gamescope/blob/7b1e43e0d713808195b561b1544a9c37ad6ad2a0/LICENSE).
Требуются Vulkan, [Wayland, wlroots с Xwayland, библиотеки X11 и выбранного способа вывода](https://github.com/ValveSoftware/gamescope/blob/7b1e43e0d713808195b561b1544a9c37ad6ad2a0/src/meson.build).
Оценивать по конкретному сбою в №66 или №70. В Xfce сначала сравнить
обычный запуск с вложенным окном при одинаковых разрешении и частоте.
[Выбор устройства Vulkan](https://github.com/ValveSoftware/gamescope/blob/7b1e43e0d713808195b561b1544a9c37ad6ad2a0/src/main.cpp#L174-L228) здесь относится
к композитору. Игру проверять независимо. Есть тесты
[положения окна](https://github.com/ValveSoftware/gamescope/blob/7b1e43e0d713808195b561b1544a9c37ad6ad2a0/tests/test_focus_placement.cpp) и
[очереди временных меток](https://github.com/ValveSoftware/gamescope/blob/7b1e43e0d713808195b561b1544a9c37ad6ad2a0/tests/test_present_timing.cpp#L46-L56).
В [CI этой ревизии](https://github.com/ValveSoftware/gamescope/actions/runs/51164460209)
прошли сборка с ASan и модульные проверки. Измерить цену дополнительной
композиции, поведение ввода, возврат из полноэкранного режима и закрытие
всех процессов. Постоянная замена рабочего сеанса не требуется.

## Производительность

В [№80](https://github.com/Kuislij/NekoOS/issues/80) исходная проблема —
[длинные кадры Direct3D 9](../windows-graphics.md) на программной графике.
Отделить холодную компиляцию от ожидания очереди и паузы VM.
Сравнение с физическим GPU вести самостоятельной серией.

**MangoHud** · [30.12.2026](https://github.com/flightlessmango/MangoHud/commit/549ac89f3917004d0f459d0476bbe007c423401a) · [MIT](https://github.com/flightlessmango/MangoHud/blob/549ac89f3917004d0f459d0476bbe007c423401a/LICENSE).
Для диагностики пригоден локальный журнал. Проверить [поддержку OpenGL и NVML](https://github.com/flightlessmango/MangoHud/blob/549ac89f3917004d0f459d0476bbe007c423401a/src/meson.build#L102-L124)
в пакете нужной разрядности. При ненулевом интервале [запись](https://github.com/flightlessmango/MangoHud/blob/549ac89f3917004d0f459d0476bbe007c423401a/src/logging.cpp#L350-L394)
берёт последнее значение периодически. Такой CSV недостаточен для p99
всех кадров. При нулевом интервале запись тоже требует наличия метрик.
Сверить число записей и точку измерения с независимым счётчиком.
В [тесте AMD](https://github.com/flightlessmango/MangoHud/blob/549ac89f3917004d0f459d0476bbe007c423401a/tests/test_amdgpu.cpp) нет подтверждения точности
телеметрии RTX. С Gamescope проект рекомендует [mangoapp](https://github.com/flightlessmango/MangoHud/blob/549ac89f3917004d0f459d0476bbe007c423401a/README.md#L284-L289).
Разделить измерение кадров игры и композитора, проверить накладные расходы
самого инструмента. Не включать оверлей там, где это запрещено.

**Feral GameMode** · [15.06.2026](https://github.com/FeralInteractive/gamemode/commit/a74b8106a2236d1f2696aa44c93bc4c8ef13b42e) · [BSD-3-Clause](https://github.com/FeralInteractive/gamemode/blob/a74b8106a2236d1f2696aa44c93bc4c8ef13b42e/LICENSE.txt).
В [сборке](https://github.com/FeralInteractive/gamemode/blob/a74b8106a2236d1f2696aa44c93bc4c8ef13b42e/meson.build) используются D-Bus, libsystemd или libelogind
и inih. [Вход и выход из режима](https://github.com/FeralInteractive/gamemode/blob/a74b8106a2236d1f2696aa44c93bc4c8ef13b42e/daemon/gamemode-context.c#L569-L645)
затрагивают несколько общесистемных параметров. В этой ревизии
[параметр `disable_splitlock` по умолчанию равен 1](https://github.com/FeralInteractive/gamemode/blob/a74b8106a2236d1f2696aa44c93bc4c8ef13b42e/daemon/gamemode-config.c#L410-L416).
**Не принимать профиль целиком.** Для оценки оставить защиту без изменений,
исключить разгон и дополнительные скрипты. Выбрать одну обратимую настройку,
проверить фактическое состояние до, во время и после выхода. Есть
[тесты двух клиентов, очистки и регулятора частоты](https://github.com/FeralInteractive/gamemode/blob/a74b8106a2236d1f2696aa44c93bc4c8ef13b42e/daemon/gamemode-tests.c#L148-L363).
Добавить случай аварийного завершения игры и службы. Если нет надёжного
возврата, функцию не включать.

В №80 сравнить на одной сцене время до первого принятого ввода, p95 и p99
интервалов кадров, число пауз, температуру, расход энергии и загрузку
сохранения. Фиксировать кэш, разрешение, частоту, синхронизацию, питание,
драйвер и фон. Проверять одно изменение за раз и повторять на второй игре.
Не объявлять ускорение при ухудшении качества или разбросе больше эффекта.

## Игровые заставки

В [№87](https://github.com/Kuislij/NekoOS/issues/87) при повторе
[сбоя регистратора](../validation-harbor-checkpoint-2026-12-30.md)
получен отказ переноса звукового потока. [Сравнение pactl и pw-metadata](../validation-harbor-routing-2026-12-30.md)
проведено отдельно от проигрывания. Для смены виртуального выхода стенда
используется штатный механизм WirePlumber для одного потока. Засчитывать
только полные пять загрузок с прежними допусками. Проверки
NVDEC, параметров композитора и графика кадров проводить отдельно, только
если этого требует локализованный сбой. Сопоставлять с метками видео,
сигналами на выходе, переходом к управлению и сохранением после пропуска.
Результаты штатного Proton и изменённого Wine учитывать отдельно от
самостоятельного исполнения EXE в NekoOS.

## Загрузки Steam в №65

Когда установленная сборка 123 обновляется до 124, в ACF может остаться
старый BuildID и признак установки. Раньше это возвращало старую рекомендацию.
Теперь в карточке игры из библиотеки показаны отдельно скачивание и подготовка.
F5 перечитывает записи с диска. Пауза, незавершённое обновление, непонятное
состояние или пропавшая при обновлении запись снимают рекомендацию.
Выбор пользователя и история сохраняются. Состояние на диске может отставать
от клиента. Фактический запуск, платформу и право владения оно не подтверждает.

Сверены флаги [steamlocate 2.1.1](https://github.com/WilliamVenner/steamlocate-rs/blob/d740b423aee82e8e742595d0cdb4edcc91c24216/src/app.rs),
[GameFinder](https://github.com/erri120/GameFinder/blob/efa23bd6d02ec07aa9fb1abe1025efafe3190d9f/src/GameFinder.StoreHandlers.Steam/Models/StateFlags.cs)
и [Lutris](https://github.com/lutris/lutris/blob/c4660d7bf8438ddf417a318e91a8dff09ece36fa/lutris/util/steam/appmanifest.py).
Из [примеров steamlocate](https://github.com/WilliamVenner/steamlocate-rs/tree/d740b423aee82e8e742595d0cdb4edcc91c24216/tests/assets)
локально проверены только числовые поля четырёх записей. В трёх случаях
флаг 4, в одном флаг 6 при совпадающем TargetBuildID и нуле скачанных байтов.
Используем существующий python-vdf и собственную логику. Сторонний код,
файлы примеров и новые зависимости не добавлялись. Откат — вернуть три
модуля game_sources, game_choice, game_window вместе с их тестами.
Формат личных записей не менялся.
