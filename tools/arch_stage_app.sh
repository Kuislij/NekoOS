#!/usr/bin/env bash
# Sent only to the manager's private copy. No database refresh or partial upgrade.
set -euo pipefail
export LC_ALL=C
die() { printf 'NEKO_STAGE_APP_ERROR: %s\n' "$*" >&2; exit 1; }
[[ ( $# == 9 || $# == 10 ) && $EUID == 0 ]] || die 'Internal managed application operation only.'
token=$1 operation=$2 snapshot=$3 core=$4 extra=$5 package=$6 version=$7 digest=$8 bytes=$9
[[ "$token" =~ ^[0-9a-f]{32}$ && "$snapshot" =~ ^[0-9]{4}/[0-9]{2}/[0-9]{2}$ &&
   "$core" =~ ^[0-9a-f]{64}$ && "$extra" =~ ^[0-9a-f]{64}$ &&
   "$digest" =~ ^[0-9a-f]{64}$ && "$bytes" =~ ^[1-9][0-9]{0,9}$ &&
   ( ( $# == 9 && "$version" =~ ^[0-9._-]+$ && ( "$package" == ristretto || "$package" == librewolf ) ) ||
     ( $# == 10 && "$package" == flatpak && "$version" == 1:1.18.4-1 && "$snapshot" == 2026/10/01 &&
       "$operation" == install && ( "${10}" == cd44e26de01044c5004cae4c4c9a00c7917ba2a743c9ff041cf3b6ea945de3fa ||
       "${10}" == cb6b24575a51ae659cd2a9aa765d072e66719794435e918783990a60d34f1c7f ||
       "${10}" == db87026b09ac7898388fd34251687cf145df83fb420988b90dee6fc76df7928e ) ) ) &&
   ( "$operation" == install || "$operation" == remove ) ]] || die 'Invalid package request.'
[[ -f /run/neko-update-staging && ! -L /run/neko-update-staging &&
   "$(cat /run/neko-update-staging)" == "$token" &&
   "$(findmnt -rn -o SOURCE,FSTYPE /home)" == '/dev/vdb ext4' &&
   "$(findmnt -rn -o SOURCE,FSTYPE /)" == '/dev/vda3 ext4' ]] || die 'Expected an isolated managed VM.'
[[ ! -e /var/lib/pacman/db.lck && ! -L /var/lib/pacman/db.lck ]] || die 'Pacman is busy.'
source /usr/local/lib/nekoos/packages.sh
systemctl stop lightdm.service
printf '%s  /var/lib/pacman/sync/core.db\n%s  /var/lib/pacman/sync/extra.db\n' \
    "$core" "$extra" | sha256sum -c - || die 'Wrong archive for the selected generation.'
cache=/var/cache/pacman/pkg
work=$(mktemp -d "$cache/.neko-app.XXXXXXXX")
cleanup() {
    rm -f -- "$work"/{local.conf,plan,package,signature,selection}
    rmdir "$work"
}
trap cleanup EXIT
config=$work/local.conf
cat > "$config" <<EOF
[options]
Architecture = x86_64
CheckSpace
SigLevel = Required TrustedOnly DatabaseOptional
LocalFileSigLevel = Required TrustedOnly
[core]
Server = file://$work
[extra]
Server = file://$work
EOF
if [[ "$operation" == install ]]; then
    if pacman -Q -- "$package" >/dev/null 2>&1; then die 'Already installed.'; fi
    file="$package-$version-x86_64.pkg.tar.zst"
    targets=("extra/$package")
    if [[ "$package" == flatpak ]]; then
        targets+=(extra/xdg-desktop-portal-gtk extra/python-gobject)
    fi
    pacman --config "$config" -Sp --needed --noconfirm \
        --print-format '%r %n %v %f %s %h' -- "${targets[@]}" | sort > "$work/selection" ||
        neko_package_error dependency transaction
    grep -Fxq -- "extra $package $version $file $bytes $digest" "$work/selection" ||
        neko_package_error dependency transaction
    if [[ "$package" == flatpak ]]; then
        # The host chooses exactly one reviewed list for this generation.
        printf '%s  %s\n' "${10}" "$work/selection" |
            sha256sum --status -c - || neko_package_error dependency transaction
    else
        [[ $(wc -l < "$work/selection") == 1 ]] || neko_package_error dependency transaction
    fi
    neko_package_plan "$config" "$snapshot" "$cache" "$work" '' "${targets[@]}"
    [[ "$(stat -c %s -- "$cache/$file")" == "$bytes" ]] || die 'Archive size differs.'
    echo NEKO_UPDATE_DOWNLOAD_READY
    pacman --config "$config" -S --noconfirm --needed -- "${targets[@]}"
    [[ "$(pacman -Q -- "$package")" == "$package $version" ]] || die 'Installation failed.'
    pacman -Qk -- "$package"
else
    selected=$(pacman --config "$config" -Rp --noconfirm --print-format '%n %v' -- "$package") ||
        neko_package_error dependency transaction
    [[ "$selected" == "$package $version" ]] || neko_package_error dependency transaction
    echo NEKO_UPDATE_DOWNLOAD_READY
    pacman --config "$config" -R --noconfirm -- "$package"
    if pacman -Q -- "$package" >/dev/null 2>&1; then die 'Removal failed.'; fi
fi
pacman -Q > /usr/share/nekoos/managed-packages.lock
rm -f -- /run/neko-update-staging
echo NEKO_UPDATE_PREPARED
