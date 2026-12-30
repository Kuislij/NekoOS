# Дорожки MP4 в Media Foundation и позиция звука в WinMM

Эксперимент [№87](https://github.com/Kuislij/NekoOS/issues/87) использует
[Wine 11.18](https://gitlab.winehq.org/wine/wine/-/tree/wine-11.18/dlls/winegstreamer).
Правки [0001](0001-mpeg4-native-tracks.patch) и [0002](0002-waveout-position.patch)
основаны на коде авторов Wine и распространяются вместе с этим кодом по
[LGPL 2.1 или более поздней версии](https://gitlab.winehq.org/wine/wine/-/blob/wine-11.18/LICENSE).
Авторство исходных файлов указано в их заголовках и
[AUTHORS](https://gitlab.winehq.org/wine/wine/-/blob/wine-11.18/AUTHORS).
Изменения проекта NekoOS от 30 декабря 2026 года касаются только
`media_source.c`, `unixlib.h`, `wg_parser.c` и [`winmm/waveform.c`](https://gitlab.winehq.org/wine/wine/-/blob/wine-11.18/dlls/winmm/waveform.c).
Бинарные библиотеки в Git не входят.

## Причина

Windows-приложение может запросить [исходный тип дорожки](https://learn.microsoft.com/en-us/windows/win32/api/mfreadwrite/nf-mfreadwrite-imfsourcereader-getnativemediatype)
до выбора декодера. В [наших программах](../probes/harbor/source.hpp)
это H.264 или AAC. В штатной сборке с декодерами GStreamer мы получили
другой тип. Код `8000ffff` в проверках `h264` и `aac` возвращает сама
тестовая программа после успешного запроса типа.

В режиме источника Media Foundation сохраняем сжатые AAC и H.264 до выбора
декодера. Для AVC из MP4 [h264parse](https://gstreamer.freedesktop.org/documentation/videoparsersbad/h264parse.html)
собирает единицы доступа в формате Annex B и добавляет параметры к ключевым
кадрам IDR. Декодер должен получать их и после перемотки. Вместо вызова
`wg_format_compare`, в котором эти два формата попадают в ветку отказа,
сверяем допустимые параметры GStreamer. Выбор зависит от типа потока.
Имена приложений, установка собственных кодеков в игру, подмена файла
и внешний проигрыватель здесь не используются.

## Как игра выбирает кадр

Harbor и Beacon следуют за позицией `waveOutGetPosition`. В Wine 11.18
`WOD_PushData` учитывает кадры, переданные аудиоклиенту, сразу после
`ReleaseBuffer`. Часть этих кадров ещё ждёт воспроизведения. Вторая
правка вычитает текущую очередь аудиоклиента под блокировкой устройства.
При временной ошибке чтения очереди сохраняется последняя позиция.
Счётчики внутри устройства 64-битные, интерфейс приложения остаётся прежним.

Эту логику проверяем на выводе при совпадении частот без конвертера ACM.
Запись и пересчёт частоты используют старый путь. Разницу проверяем
[независимой программой](../../../docs/windows-audio-clock.md), затем в игре.

## Как собрать для испытаний

Нужны рабочее дерево Linux, обычный пользователь, собранный корень
Arch desktop со снимком 2026/09/29, bubblewrap, Git и curl. Внешние
загрузки включаются явно. Каталог кэша создайте с правами 0700.

```sh
mkdir -m 700 build/harbor-cache
bash os arch test-intro --build-modules build/reader-01 --cache build/harbor-cache --download
bash os arch test-intro --build-modules build/reader-02 --cache build/harbor-cache
cmp build/reader-01/build.json build/reader-02/build.json
```

Сборщик сверяет PKGBUILD с суммой из `.BUILDINFO` подписанного пакета
`wine 11.18-1`, архив с SHA-512 из рецепта и подпись тега Wine с закреплённым
ключом. Рецепт не исполняется. При повторном запуске офлайн проверяются
те же файлы. Компиляторы берутся из пяти подписанных пакетов Arch.
Сборка выполняется без сети в отдельном каталоге. Версии и контрольные
суммы обеих сборок есть в [отчёте](../../../docs/validation/harbor-clock-build-2026-12-30.json).
Шесть модулей winegstreamer совпадают с [первой сборкой](../../../docs/validation/harbor-build-2026-12-30.json).

Получатся `control` из исходного Wine и `neko` с двумя правками. У каждого
варианта четыре DLL и одна общая Unix-библиотека. Их нужно проверять вместе
в одноразовой VM с исходными [EXE и клипом](../../../docs/windows-intro.md).
Команда оставляет установленный Wine, основной профиль и Live ISO без изменений.
При смене Wine, компилятора, источника или снимка перепроверьте ABI,
контрольную сборку и воспроизведение до изменения ожидаемых сумм.
