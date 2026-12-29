#!/usr/bin/env bash
# Only uploaded to /run inside a throwaway staging VM by test-packages.
# pacman, the trusted keyring, and the final installation always stay real.
set -euo pipefail
export LC_ALL=C
export CASE="$1"
shift
[[ $EUID == 0 && "$1" == /usr/local/bin/neko-update && "$2" == prepare ]]
export SNAPSHOT="$4"
export FIXTURE
FIXTURE=$(mktemp -d /run/neko-fixture.XXXXXXXX)
trap 'rm -f -- "$FIXTURE"/{plan,valid}; rmdir "$FIXTURE"' EXIT

df() {
    if [[ "$CASE" == space ]]; then
        printf 'Avail\n50\n'
    else
        /usr/bin/df "$@"
    fi
}

pacman() {
    if [[ " $* " != *' -Sup '* ]]; then
        /usr/bin/pacman "$@"
        return
    fi
    # Keep the transaction set intact. Fetch the small target first so tests
    # need not download a browser before rejecting a broken signature.
    local name file sha repo size sig other
    /usr/bin/pacman "$@" > "$FIXTURE/plan" || return 1
    read -r name file sha repo size sig < <(awk '$1 == "tzdata"' "$FIXTURE/plan") || return 1
    [[ "$name" == tzdata && "$file" =~ ^tzdata-[A-Za-z0-9._+-]+$ && "$sha" =~ ^[0-9a-f]{64}$ ]] || return 1
    if [[ "$CASE" != not-found && "$CASE" != network ]]; then
        # Acquire a genuine archive file and verify its pinned checksum before
        # simulating different responses at the boundary of the network client.
        (
            unset -f curl
            source /usr/local/lib/nekoos/packages.sh
            neko_fetch_file "$SNAPSHOT" "$repo" "$name" "$file" "$FIXTURE/valid" 10485760
            echo "$sha  $FIXTURE/valid" | sha256sum --status -c -
        ) >&2 || return 1
    fi
    local target="/var/cache/pacman/pkg/$file"
    [[ ! -e "$target" && ! -L "$target" && ! -e "$target.sig" && ! -L "$target.sig" ]] || return 1
    case "$CASE" in
        cache)
            cp -- "$FIXTURE/valid" "$target" || return 1
            printf damaged >> "$target" ;;
        wrong-signature)
            other=$(awk '$1 != "tzdata" && length($6)>40 {print $6; exit}' "$FIXTURE/plan")
            [[ -n "$other" && "$other" != "$sig" ]] || return 1
            printf %s "$other" | base64 -d > "$target.sig" || return 1 ;;
        missing-signature) sig='(null)' ;;
    esac
    printf '%s %s %s %s %s %s\n' "$name" "$file" "$sha" "$repo" "$size" "$sig"
    awk '$1 != "tzdata"' "$FIXTURE/plan"
}

curl() {
    local url="${!#}" route out=''
    if [[ "$url" != */tzdata-*.pkg.tar.* ]]; then
        /usr/bin/curl "$@"
        return
    fi
    while (( $# )); do
        if [[ "$1" == --output ]]; then out="$2"; break; fi
        shift
    done
    [[ "$out" == /var/cache/pacman/pkg/.neko-update.*/package ||
       "$out" == /var/cache/pacman/pkg/.neko-update.*/signature ]] || return 2
    case "$url" in
        https://archive.archlinux.org/repos/*) route=primary ;;
        https://umea.archive.pkgbuild.com/repos/*) route=secondary ;;
        https://umea.archive.pkgbuild.com/packages/t/tzdata/*) route=packages ;;
        *) return 2 ;;
    esac
    printf 'NEKO_FIXTURE_ROUTE=%s\n' "$route" >&2
    if [[ "$CASE" == not-found || "$url" == *.sig ]]; then printf 404; return 22; fi
    if [[ "$CASE" == network ]]; then printf 000; return 7; fi
    if [[ "$route" == primary && "$CASE" != bad-primary ]]; then printf 000; return 7; fi
    if [[ "$route" == secondary && "$CASE" != bad-secondary ]]; then printf 404; return 22; fi
    cp -- "$FIXTURE/valid" "$out" || return 23
    if [[ "$CASE" == bad-* ]]; then printf changed >> "$out"; fi
    printf 200
}
export -f df pacman curl
printf 'NEKO_QA_BEFORE=%s\n' "$(/usr/bin/pacman -Q tzdata)"
result=0
"$@" || result=$?
printf 'NEKO_QA_AFTER=%s\n' "$(/usr/bin/pacman -Q tzdata)"
exit "$result"
