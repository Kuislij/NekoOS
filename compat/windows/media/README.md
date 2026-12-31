# Media Foundation, WinMM и XAudio2 в Wine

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

## XAudio2 без устройства вывода

[Правка 0003](0003-xaudio-mastering-voice.patch) для [№59](https://github.com/Kuislij/NekoOS/issues/59)
и [№53](https://github.com/Kuislij/NekoOS/issues/53) применяется отдельно от первых двух.
Исходник [xaudio_dll.c](https://github.com/wine-mirror/wine/blob/7b3fff76fa5178f6ce0141b2c776afa2a822f101/dlls/xaudio2_7/xaudio_dll.c)
общий для нескольких выпусков XAudio2. Сборка в этой проверке ограничена
`xaudio2_8.dll` для i386 и x86-64. Другие DLL в госте остаются штатными.

В Wine 11.18 метод `CreateMasteringVoice` отмечал выход занятым и отдавал
указатель независимо от кода [FAudio](https://github.com/wine-mirror/wine/blob/7b3fff76fa5178f6ce0141b2c776afa2a822f101/libs/faudio/src/FAudio.c).
При отсутствии устройства результат операции был ложным. Теперь
распределение фиксируется только после успешного ответа. При ошибке
освобождаем цепочку эффектов, оставляем указатель пустым и позволяем
повторный вызов. Если запросили устройство по умолчанию и подтверждено
отсутствие выходов, возвращаем [код 0x80070490](https://learn.microsoft.com/en-us/windows/win32/api/xaudio2/nf-xaudio2-ixaudio2-createmasteringvoice).
При иной ошибке создания сохраняем код FAudio. В [оригинальной игре](https://github.com/OpenTTD/OpenTTD/blob/16.0/src/sound/xaudio2_s.cpp)
уже есть проверка неудачного создания выхода. Правка не знает имени игры.

### Воспроизведение сборки

На той же Arch-базе, что и в [№87](../../../docs/windows-intro.md),
используйте приватный кэш в Linux. Первый запуск с `--download` нужен
только при отсутствии проверенных исходников и инструментов. Папки
назначения создаются заново, существующие наборы не перезаписываются.

```sh
python3 -IB tools/arch_xaudio_build.py --build build/xaudio-01 --cache build/harbor-cache
python3 -IB tools/arch_xaudio_build.py --verify build/xaudio-01
python3 -IB tools/arch_xaudio_build.py --probes build/xaudio-probe-01
```

Сверяются подпись выпуска Wine, снимок пакетов Arch, рецепт, пять пакетов
кросс-компилятора, исходник [проверки](../probes/xaudio/output.c), правка и все
четыре бинарных модуля. [Состав сборки](../../../docs/validation/xaudio-build-2026-12-31.json)
и [эталон Windows 11](../../../docs/validation/xaudio-windows-2026-12-31.json)
содержат суммы. Обе программы проверяют наличие устройства вывода.
При его наличии дважды создают выход и передают по 4 800 кадров тишины.
[Счётчик фреймов](https://learn.microsoft.com/en-us/windows/win32/api/xaudio2/ns-xaudio2-xaudio2_voice_state)
читается до завершения потока. Наличие звука в самой игре проверяется отдельно.
Без выхода программа проверяет два отказа и не использует ложный указатель.

Изменение Wine распространяется по LGPL-2.1-or-later. См. [авторство,
зависимости и границы опыта](../../../docs/licenses.md#xaudio2-в-wine-1118).
Ни одна DLL не записывается в основной образ NekoOS. Выход из одноразовой
машины убирает подмонтированные файлы, следующая чистая загрузка использует
библиотеки из пакета Arch.
