#!/usr/bin/env bash
# Called only by measure_guest_resume.py on a disposable disk. The first
# two replies reproduce the recorded timeout and 503. The third is HTTPS.
set -euo pipefail
export LC_ALL=C
[[ $EUID == 0 && $0 == /run/neko-package-qa && $# == 0 && ! -e /dev/vdb ]]
source /usr/local/lib/nekoos/packages.sh
readonly TRIAL_FILE=librewolf-156.0.1_1-1-x86_64.pkg.tar.zst
readonly TRIAL_PIN=131729e586f71560f3dbd76d0ace6132ce7a6f6c46781c857e661b6cb05cf63d
readonly TRIAL_RECEIVED=100597688 TRIAL_FULL=102321020
readonly TRIAL_SOURCE_URL="https://umea.archive.pkgbuild.com/packages/l/librewolf/$TRIAL_FILE"
printf '%s  %s\n' \
    bb477fc11a9f3c19f3da2eced7869ab98c84c7d33dece62807458fdca43d018a /var/lib/pacman/sync/core.db \
    399231e477e0aaf0afe0a79dd1cd82695236ba8259e454219b4254898112aed1 /var/lib/pacman/sync/extra.db |
    sha256sum --status -c -
umask 077
trial=$(mktemp -d /var/tmp/neko-fetch.XXXXXXXX)
trap 'rm -f -- "$trial"/{seed,proof,request,before} "$trial"/cache/"$TRIAL_FILE"{,.sig} "$trial"/work/{plan,package,signature}
      rmdir "$trial"/{cache,work} "$trial"' EXIT
mkdir "$trial"/{cache,work}
pacman -Q > "$trial/before"
request=(pacman --config /etc/pacman.conf -Sp --needed --noconfirm extra/librewolf --print-format '%n %f %h %r %g')
"${request[@]}" > "$trial/request"
[[ $(wc -l < "$trial/request") == 1 ]]
read -r pkg archive digest repo signed extra < "$trial/request"
[[ $pkg == librewolf && $archive == "$TRIAL_FILE" && $digest == "$TRIAL_PIN" && $repo == extra && -z $extra ]]
printf %s "$signed" | base64 -d > "$trial/proof"
# Fetch one full file as the known-good source for a reproducible split.
# The setup transfer is recorded separately from the replay.
command curl -q --silent --show-error --fail --location --proto '=https' --proto-redir '=https' \
    --max-filesize "$TRIAL_FULL" --connect-timeout 12 --max-time 1200 --output "$trial/seed" -- "$TRIAL_SOURCE_URL"
[[ $(stat -c %s "$trial/seed") == "$TRIAL_FULL" ]]
printf '%s  %s\n' "$TRIAL_PIN" "$trial/seed" | sha256sum --status -c -
pacman-key --verify "$trial/proof" "$trial/seed"
echo "NEKO_RESUME_SEED bytes=$TRIAL_FULL verified=1"

curl() {
    local url="${!#}" out='' offset=0 prev='' arg
    for arg in "$@"; do
        if [[ $prev == --output ]]; then out=$arg; fi
        if [[ $prev == --continue-at ]]; then offset=$arg; fi
        prev=$arg
    done
    [[ "$out" == "$trial/work/package" && "$1" == -q ]] || return 2
    case "$url" in
        "https://archive.archlinux.org/repos/2026/09/29/extra/os/x86_64/$TRIAL_FILE")
            [[ "$offset" == 0 ]] || return 2
            head -c "$TRIAL_RECEIVED" "$trial/seed" > "$out" || return 23
            printf 200
            return 28 ;;
        "https://umea.archive.pkgbuild.com/repos/2026/09/29/extra/os/x86_64/$TRIAL_FILE")
            [[ "$offset" == "$TRIAL_RECEIVED" ]] || return 2
            printf 503
            return 22 ;;
        "$TRIAL_SOURCE_URL")
            [[ "$offset" == "$TRIAL_RECEIVED" || "$offset" == 0 ]] || return 2
            command curl "$@" ;;
        *) return 2 ;;
    esac
}
neko_package_plan /etc/pacman.conf 2026/09/29 "$trial/cache" "$trial/work" '' extra/librewolf
cmp "$trial/seed" "$trial/cache/$TRIAL_FILE"
cmp "$trial/proof" "$trial/cache/$TRIAL_FILE.sig"
pacman -Q | cmp "$trial/before" -
echo NEKO_RESUME_GUEST_OK
