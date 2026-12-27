#!/usr/bin/env bash
set -euo pipefail
bash /usr/local/lib/nekoos/setup-desktop.sh --development
(
    cd /usr/local/lib/nekoos
    clean=(/usr/bin/env -i HOME=/ PATH=/usr/bin LC_ALL=C)
    "${clean[@]}" /usr/bin/pkg-config --exists 'libwnck-3.0 >= 43'
    read -r -a flags <<< "$("${clean[@]}" /usr/bin/pkg-config --cflags --libs libwnck-3.0)"
    "${clean[@]}" /usr/bin/cc -std=c17 -O2 -Wall -Wextra -Wformat=2 -Werror -fPIE -pie -Wl,-z,relro,-z,now \
        -fstack-protector-strong -D_FORTIFY_SOURCE=3 -o vbox-windows vbox-windows.c "${flags[@]}"
    chmod 0755 vbox-windows
)
install -d -m 0755 /usr/share/nekoos
printf 'ephemeral-live\n' > /usr/share/nekoos/live-mode
# Archiso removes build caches. Prepare fonts before SVG decoding starts;
# do not relax glycin's image-decoder sandbox to permit cache writes.
systemctl enable neko-live-font-cache.service
# The upstream unit runs only in VirtualBox (ConditionVirtualization=oracle).
# Its XDG autostart entry starts the per-session VMSVGA client in Xfce.
systemctl enable vboxservice.service
# No network login or first-boot installation services are enabled.
systemctl mask sshd.service sshd.socket systemd-gpt-auto-generator.service
install -d -m 0755 /etc/systemd/system-generators
ln -sf /dev/null /etc/systemd/system-generators/systemd-gpt-auto-generator
ln -sf /dev/null /etc/systemd/system-generators/systemd-gpt-auto-generator.efi
printf 'Server = https://geo.mirror.pkgbuild.com/$repo/os/$arch\n' > /etc/pacman.d/mirrorlist
# Replace the persistent VM's message. This image has no writable system disk.
cat > /home/neko/README-NekoOS.txt <<'EOF'
Добро пожаловать в NekoOS Live!

Это временный рабочий стол. После выключения или перезагрузки файлы,
добавленные программы и настройки исчезнут. Установщика пока нет.
Внутренние диски компьютера автоматически не подключаются.

На нижней панели откройте «Приложения NekoOS». Другой способ — Alt+F2,
затем neko-apps и Enter. Поиск открывается по Ctrl+F. Введите название
и нажмите Ctrl+O для запуска. В Live уже есть браузер Firefox, редактор
Mousepad, файловый менеджер Thunar и просмотрщик изображений Ristretto.
Закрепление выбирает версию в каталоге и не меняет системные пакеты.
Для переключения русской и английской раскладок нажмите Alt+Shift.

Если вы запустили NekoOS в VirtualBox, измените размер окна или разверните
его. При стандартных настройках правый Ctrl освобождает клавиатуру,
а правый Ctrl+F включает и выключает полноэкранный режим.
Чтобы вернуться к текущему сеансу позже, при закрытии окна VirtualBox
выберите сохранение состояния машины. Это не резервная копия файлов.

Пользователь и пароль демонстрационного сеанса — neko.
Для выключения используйте меню в правом верхнем углу рабочего стола.
Сведения о лицензиях программ находятся в /usr/share/licenses.
EOF
chown neko:neko /home/neko/README-NekoOS.txt
# This image-only hook must not run again when a live user installs a package.
rm -f /etc/pacman.d/hooks/95-neko-live.hook
printf 'NEKO_LIVE_CONFIGURED\n'
