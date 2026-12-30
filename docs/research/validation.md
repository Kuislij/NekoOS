# Производительность и выбор проверок

<details>
<summary>Просмотренные ревизии на 30 декабря 2026 года</summary>

| Источник | Коммит | Дата коммита |
| --- | --- | --- |
| CachyOS/linux-cachyos | [b98f8d1b](https://github.com/CachyOS/linux-cachyos/commit/b98f8d1bdaaa2bcac228b7693ae7a4b985dfb709) | 2026-12-26 |
| openeuler-mirror/A-Tune | [0cd84cd5](https://github.com/openeuler-mirror/A-Tune/commit/0cd84cd5ca4c126903b9f1e5ca8f95836cc72c89) | 2026-12-29 |
| phoronix-test-suite/phoronix-test-suite | [30d8c85f](https://github.com/phoronix-test-suite/phoronix-test-suite/commit/30d8c85fe95db91ac830f4cfebf80e1716983578) | 2026-12-20 |
| axboe/fio | [8aea6e66](https://github.com/axboe/fio/commit/8aea6e6622d003e74c6e95332239fb6eb17a814b) | 2026-12-22 |
| os-autoinst/openQA | [0a264848](https://github.com/os-autoinst/openQA/commit/0a264848a62a6bc835446b140e159e6d1e747f68) | 2026-12-29 |
| os-autoinst/os-autoinst | [03e6416b](https://github.com/os-autoinst/os-autoinst/commit/03e6416b9b6f6d3e44348b90eaa4658027c9f81a) | 2026-12-21 |
| os-autoinst/os-autoinst-distri-opensuse | [28d7d220](https://github.com/os-autoinst/os-autoinst-distri-opensuse/commit/28d7d220f49ad53729cb5162fe50f2f7e29c1053) | 2026-12-30 |

</details>

[Каталог](README.md) · [Замеры NekoOS](../performance.md) · [№77](https://github.com/Kuislij/NekoOS/issues/77) · [№80](https://github.com/Kuislij/NekoOS/issues/80) · [№15](https://github.com/Kuislij/NekoOS/issues/15)

**Сначала использовать имеющиеся данные.** В [№78](../validation-session-initrd-2026-12-29.md) уже сравнивались варианты initramfs. [№79](../validation-storage-2026-12-29.md) учитывает место и повторную подготовку. [Измеритель](../../tools/arch_measure.py) регистрирует действия пользователя, [сравнение](../../tools/arch_compare.py) учитывает конфигурацию, число наблюдений и разброс. Оставить их основой. Всё ниже — предложения для будущих серий.

## Оптимизация

### CachyOS

В [linux-cachyos](https://github.com/CachyOS/linux-cachyos) изучен репозиторий сборочных рецептов. [Лицензионный файл репозитория](https://github.com/CachyOS/linux-cachyos/blob/b98f8d1bdaaa2bcac228b7693ae7a4b985dfb709/LICENSE.md) содержит GPLv3, а [метаданные пакета ядра](https://github.com/CachyOS/linux-cachyos/blob/b98f8d1bdaaa2bcac228b7693ae7a4b985dfb709/linux-cachyos/.SRCINFO) указывают GPL-2.0-only. Отдельно проверять условия патчей и инструментария. [Сборка](https://github.com/CachyOS/linux-cachyos/blob/b98f8d1bdaaa2bcac228b7693ae7a4b985dfb709/linux-cachyos/PKGBUILD#L195-L240) использует, среди прочего, binutils, pahole, Rust и опционально LLVM. [Build and lint](https://github.com/CachyOS/linux-cachyos/actions/runs/51923490196) успешен. Это не сравнение производительности.

**Нельзя судить о рабочем ядре по шаблону.** В [исходном config](https://github.com/CachyOS/linux-cachyos/blob/b98f8d1bdaaa2bcac228b7693ae7a4b985dfb709/linux-cachyos/config#L594) HZ равна 300. В [настройках пакета](https://github.com/CachyOS/linux-cachyos/blob/b98f8d1bdaaa2bcac228b7693ae7a4b985dfb709/linux-cachyos/PKGBUILD#L61-L74) по умолчанию указано 1000, затем [рецепт меняет конфигурацию](https://github.com/CachyOS/linux-cachyos/blob/b98f8d1bdaaa2bcac228b7693ae7a4b985dfb709/linux-cachyos/PKGBUILD#L413-L420). Нужно фиксировать итоговый конфиг, активный планировщик, параметры запуска и набор патчей. Аналогично присутствие BFQ, zram или sched_ext в файле не доказывает их использование.

Для №80 сначала сравнить штатное ядро с **одним** обратимым изменением в пользовательском пространстве. Изменения ядра по совместимости рассматривать только по [№54](https://github.com/Kuislij/NekoOS/issues/54). Не переносить пакет ядра вместе с настройками по умолчанию. При испытании другого ядра сохранить согласованные драйверы и [поколение возврата](recovery.md).

### openEuler A-Tune

[Репозиторий на Gitee](https://gitee.com/openeuler/A-Tune) указывает на [AtomGit](https://atomgit.com/openeuler/A-Tune). Изучены [обработчик профиля на Gitee](https://gitee.com/openeuler/A-Tune/blob/master/modules/server/profile/profile.go) и [ревизия зеркала openEuler](https://github.com/openeuler-mirror/A-Tune/blob/0cd84cd5ca4c126903b9f1e5ca8f95836cc72c89/modules/server/profile/profile.go#L1021). [MulanPSL-2.0](https://github.com/openeuler-mirror/A-Tune/blob/0cd84cd5ca4c126903b9f1e5ca8f95836cc72c89/License/LICENSE), [Go, gRPC и protobuf](https://github.com/openeuler-mirror/A-Tune/blob/0cd84cd5ca4c126903b9f1e5ca8f95836cc72c89/go.mod). Проверка [команды возврата](https://github.com/openeuler-mirror/A-Tune/blob/0cd84cd5ca4c126903b9f1e5ca8f95836cc72c89/tests/test_atune-adm_rollback.sh#L35) охватывает код завершения. В NekoOS нужно сверять сами значения после возврата, включая аварийное завершение. [Профиль fio](https://github.com/openeuler-mirror/A-Tune/blob/0cd84cd5ca4c126903b9f1e5ca8f95836cc72c89/profiles/basic-test-suite/baseline/fio.conf) меняет несколько параметров очереди сразу. Взять идею именованного обратимого профиля и снимка исходных значений. Автоматический подбор, дополнительные службы и серверные профили не включать.

### Phoronix Test Suite и fio

**Phoronix Test Suite** · [PHP CLI](https://github.com/phoronix-test-suite/phoronix-test-suite/blob/30d8c85fe95db91ac830f4cfebf80e1716983578/README.md), [GPL-3.0-or-later для менеджера](https://github.com/phoronix-test-suite/phoronix-test-suite/blob/30d8c85fe95db91ac830f4cfebf80e1716983578/pts-core/objects/client/pts_test_run_manager.php#L9-L20), лицензии профилей и загружаемых программ учитывать отдельно. В [менеджере запусков](https://github.com/phoronix-test-suite/phoronix-test-suite/blob/30d8c85fe95db91ac830f4cfebf80e1716983578/pts-core/objects/client/pts_test_run_manager.php#L49-L106) есть изменение числа повторов по разбросу. [Внутренняя самопроверка](https://github.com/phoronix-test-suite/phoronix-test-suite/blob/30d8c85fe95db91ac830f4cfebf80e1716983578/pts-core/commands/debug_self_test.php) не доказывает точность выбранного профиля. Заимствовать описание нагрузки и запись параметров. Для принятия решения оставить единое правило сравнения №77. До измерения зафиксировать условия расширения серии для обеих сторон. Никаких автоматических отправок результатов.

**Конкретное ограничение.** В [pts/fio 2.2.0](https://github.com/phoronix-test-suite/phoronix-test-suite/blob/30d8c85fe95db91ac830f4cfebf80e1716983578/ob-cache/test-profiles/pts/fio-2.2.0/test-definition.xml#L5-L23) указаны fio 3.40, три повтора и сборочные зависимости включая libaio. [Сценарий профиля](https://github.com/phoronix-test-suite/phoronix-test-suite/blob/30d8c85fe95db91ac830f4cfebf80e1716983578/ob-cache/test-profiles/pts/fio-2.2.0/install.sh#L31-L54) задаёт глубину очереди 64, размер 1 ГиБ и выключает задержки и процентили. Такой результат нельзя использовать как p99 задержки накопителя. Скрипты профилей являются исполняемым кодом и требуют собственной проверки.

**fio** · [текст GPLv2](https://github.com/axboe/fio/blob/8aea6e6622d003e74c6e95332239fb6eb17a814b/COPYING), [расчёт процентилей завершения I/O](https://github.com/axboe/fio/blob/8aea6e6622d003e74c6e95332239fb6eb17a814b/stat.c#L151), [проверка процентилей на Python](https://github.com/axboe/fio/blob/8aea6e6622d003e74c6e95332239fb6eb17a814b/t/latency_percentiles.py). В просмотренной ревизии [QEMU успешен](https://github.com/axboe/fio/actions/runs/51159109719), [общий CI завершился ошибкой](https://github.com/axboe/fio/actions/runs/51159109625). Перед возможным использованием выбрать проверенный пакет и проверить поддержку нужного движка I/O. Ограничить нагрузку временным файлом на отдельном тестовом томе, задать предел места и записанных байтов. Не направлять запись на устройство или пользовательские файлы. Сопоставлять распределение задержек ввода-вывода с задержкой реального действия в NekoOS.

### Гипотезы для будущих измерений

| Изменить только один фактор | Основной признак выигрыша | Проверка побочного эффекта |
| --- | --- | --- |
| Снизить вес CPU фоновой подготовки поколения на время игры | p99 времени кадра и p95 ответа на ввод при той же сцене | Длительность и успешность обновления, питание и температура |
| При одинаковом лимите памяти сравнить штатную подкачку с одним вариантом сжатия | Паузы переключения окон, давление памяти и число чтений с диска | CPU, аварийное завершение, доступный объём памяти и состояние документа |
| Ограничить фоновый ввод-вывод обновителя на выбранном устройстве | Время сохранения в Mousepad и задержки чтения при распаковке | Пиковое место, записанные байты, время подготовки, отказ и повтор |
| Сравнить один параметр планирования на неизменном наборе патчей | Готовность Xfce к вводу и задержка под нагрузкой | Простой, батарея, стабильность модулей и возврат старого поколения |

Для каждого сравнения сохранять отрицательные результаты, исходные ряды, частоту и разрешение экрана, питание и состояние кэша. Чередовать варианты на одном стенде. Не смешивать VM, WSL и физическое оборудование. По [кадрам игры](graphics-games.md#производительность) обязательно показать полноту журнала. Различать процентиль по кадрам и разброс между повторами.

## Автоматизация

**openQA** · [архитектура и документация](https://open.qa/docs/), [распределение заданий](https://github.com/os-autoinst/openQA/blob/0a264848a62a6bc835446b140e159e6d1e747f68/lib/OpenQA/Scheduler/Model/Jobs.pm#L56) под GPL-2.0-or-later, [Perl, Mojolicious, PostgreSQL и Minion](https://github.com/os-autoinst/openQA/blob/0a264848a62a6bc835446b140e159e6d1e747f68/cpanfile). Полезны явные зависимости, причина ожидания и [испытание циклических зависимостей](https://github.com/os-autoinst/openQA/blob/0a264848a62a6bc835446b140e159e6d1e747f68/t/05-scheduler-dependencies.t#L152). Состояние очереди стенда отделять от результата теста. Установка отдельного сервера сейчас дублирует управление QEMU.

**os-autoinst** · [области сопоставления экрана](https://github.com/os-autoinst/os-autoinst/blob/03e6416b9b6f6d3e44348b90eaa4658027c9f81a/needle.pm#L71-L115) под GPL-2.0-or-later, [Perl и OpenCV](https://github.com/os-autoinst/os-autoinst/blob/03e6416b9b6f6d3e44348b90eaa4658027c9f81a/dependencies.yaml). [Проверка с исключённой областью](https://github.com/os-autoinst/os-autoinst/blob/03e6416b9b6f6d3e44348b90eaa4658027c9f81a/t/01-test_needle.t#L110) полезна для часов на панели, курсора и динамических полей. Для [сценария openSUSE](https://github.com/os-autoinst/os-autoinst-distri-opensuse) [подготовка диска](https://github.com/os-autoinst/os-autoinst-distri-opensuse/blob/28d7d220f49ad53729cb5162fe50f2f7e29c1053/schedule/yast/opensuse/modify_existing_partition.yaml) отделена от установки. [Модуль загрузчика](https://github.com/os-autoinst/os-autoinst-distri-opensuse/blob/28d7d220f49ad53729cb5162fe50f2f7e29c1053/tests/installation/bootloader.pm) помечен FSFAP, [у других сценариев лицензии отличаются](https://github.com/os-autoinst/os-autoinst-distri-opensuse/blob/28d7d220f49ad53729cb5162fe50f2f7e29c1053/README.md). Использовать принцип. Не копировать эталоны разрешения и темы другой ОС.

Для №40 сохранять кадр до подтверждения и проверять, какой диск фактически изменён. Для №69 проверять область сцены вместе с данными о процессе и устройстве. Совпадение изображения само по себе не подтверждает ввод, корректную запись данных или аппаратный рендеринг.

### Как сократить повторные проверки

Перед планированием связать затронутый компонент с его потребителями. Сопоставлять идентификаторы входных артефактов и сценария, конфигурацию стенда, версии инструментов, состояние данных и условия нагрузки. В отчёте показать причину каждого решения и ссылку на исходное свидетельство. Если зависимость неизвестна, расширить набор проверок. Использовать старое наблюдение для планирования, не выдавая его за новый прогон.

| Изменение | Минимальная направленная проверка в разработке | Когда расширять |
| --- | --- | --- |
| Только текст документации | Ссылки и соответствие очереди | При изменении требований пересмотреть критерии будущего выпуска |
| Диалог установки | Отмена, порядок устройств, ввод и снимок области | При изменении плана записи проверить обе прошивки, обрыв и весь контрольный диск |
| Графическая библиотека или драйвер | 32/64-битные сцены, фактическое устройство, возврат | При первом отличии добавить адресные [проверки Khronos](graphics-games.md#проверка-ускорения), сверить журнал и содержимое кадра |
| Смена среды Windows | Запуск, права и сохранение затронутых приложений | При общей правке загрузчика повторить №90 и №91, отказы и контрольный образец |
| Подготовка корня или цепочка доверия | Отказ до переключения, предыдущий корень, история выпусков | Проверить обе прошивки, первый вход и восстановление с текущим HOME |

Для начала применить правило к имеющимся материалам [№68](../driver-update.md), [№71](../video.md) и [№87](../validation-harbor-checkpoint-2026-12-30.md). Сохранилась ли каждая известная ошибка, включая отсутствие измерений? Сколько запусков и времени можно было бы сэкономить? Затем сравнить прогноз с уже запланированными полными сериями до изменения порядка запуска. Зафиксировать все ложные пропуски и стоимость поддержки. Для №15 сохранить обязательные условия выпуска. Платные и физические стенды автоматически не включать.
