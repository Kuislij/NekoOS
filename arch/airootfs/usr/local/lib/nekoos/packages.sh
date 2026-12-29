#!/usr/bin/env bash
# Only use entries from the host-approved databases. No mirror URL comes
# from a package. Network failures and verification failures are distinct.
neko_package_error() {
    printf 'NEKO_PACKAGE_ERROR code=%s package=%s\n' "$1" "$2" >&2
    exit 1
}

neko_fetch_file() {
    local snapshot=$1 repo=$2 name=$3 filename=$4 output=$5 limit=$6 pin=${7:-}
    local route url status result reason base bytes expected offset=0
    local size=${8:-0} speed fallback=0 deadline=600
    local -a resume=()
    # output is new and private to this operation. Never resume from the
    # package cache, another invocation, an unpinned input or a signature.
    [[ ! -e "$output" && ! -L "$output" ]] || neko_package_error unsafe_cache "$name"
    [[ -z "$pin" || ( "$pin" =~ ^[0-9a-f]{64}$ && "$filename" != *.sig ) ]] ||
        neko_package_error invalid_plan "$name"
    [[ "$size" =~ ^(0|[1-9][0-9]{0,11})$ ]] || neko_package_error invalid_plan "$name"
    for route in primary secondary packages last; do
        speed=1024
        # A sustained rate below size/deadline cannot finish this package
        # on time. Try the other routes early. Keep the original policy as
        # a last resort if the primary is the only one with a working body.
        if [[ "$route" == last ]]; then
            (( fallback )) || break
            route=primary
        elif [[ "$route" == primary && -n "$pin" ]] && (( size >= 16 * 1024 * 1024 )); then
            speed=$(((size + deadline - 1) / deadline))
        fi
        case "$route" in
            primary)   base="https://archive.archlinux.org/repos/$snapshot/$repo/os/x86_64" ;;
            secondary) base="https://umea.archive.pkgbuild.com/repos/$snapshot/$repo/os/x86_64" ;;
            packages)  base="https://umea.archive.pkgbuild.com/packages/${name:0:1}/$name" ;;
        esac
        url="$base/$filename"
        while :; do
            expected=200
            resume=()
            if (( offset )); then
                expected=206
                resume=(--continue-at "$offset")
            fi
            result=0
            status=$(curl -q --silent --show-error --fail --location --proto '=https' --proto-redir '=https' \
                --connect-timeout 8 --speed-time 30 --speed-limit "$speed" --max-time "$deadline" \
                --max-filesize "$((limit - offset))" "${resume[@]}" --write-out '%{response_code}' \
                --output "$output" -- "$url") || result=$?
            [[ "$status" =~ ^[0-9]{3}$ ]] || neko_package_error transfer_status "$name"
            bytes=0
            if [[ -e "$output" || -L "$output" ]]; then
                [[ -f "$output" && ! -L "$output" && "$(stat -c %h -- "$output")" == 1 ]] ||
                    neko_package_error unsafe_cache "$name"
                bytes=$(stat -c %s -- "$output")
                (( bytes <= limit )) || neko_package_error size_limit "$name"
            fi
            if [[ "$result" == 0 && "$status" == "$expected" ]]; then
                (( bytes > offset )) || neko_package_error transfer_status "$name"
                # The caller still checks the entire package digest and its
                # detached signature before any cache entry can be published.
                printf 'NEKO_PACKAGE_FETCH package=%s route=%s http=%s bytes=%s file=%s resumed=%s\n' \
                    "$name" "$route" "$status" "$bytes" "$filename" "$offset"
                return 0
            fi
            if (( offset )) && [[ "$result:$status" == 33:200 || "$result:$status" == 63:200 ||
                                  "$result:$status" == 22:416 ]]; then
                # A server ignoring Range may hit curl's suffix cap first.
                # Make exactly one whole-file attempt on this route.
                printf 'NEKO_PACKAGE_RESTART package=%s route=%s http=%s curl=%s\n' \
                    "$name" "$route" "$status" "$result" >&2
                rm -f -- "$output"
                offset=0
                continue
            fi
            case "$result:$status" in
                22:404|22:410) reason=not_found ;;
                22:408|22:429|22:5??) reason=http_unavailable ;;
                5:*|6:*|7:*|18:*|28:*|52:*|55:*|56:*|92:*) reason=network ;;
                23:*) neko_package_error local_write "$name" ;;
                63:*) neko_package_error size_limit "$name" ;;
                51:*|58:*|60:*|77:*|83:*|90:*|91:*) neko_package_error tls_trust "$name" ;;
                *) neko_package_error transfer_refused "$name" ;;
            esac
            printf 'NEKO_PACKAGE_ROUTE_FAILURE package=%s route=%s reason=%s http=%s curl=%s bytes=%s\n' \
                "$name" "$route" "$reason" "$status" "$result" "$bytes" >&2
            if [[ "$result:$status" == 28:200 ]] && (( speed > 1024 && bytes > 0 )); then
                fallback=1
            fi
            # A failed request with no body can leave the prior prefix
            # intact. Error bodies and truncated or oversized data cannot
            # become the next offset.
            if [[ -n "$pin" && "$reason" == network && "$status" == "$expected" ]] &&
                    (( bytes >= 1048576 && bytes > offset && bytes < limit )); then
                offset=$bytes
            elif (( !offset || bytes != offset )); then
                rm -f -- "$output"
                offset=0
            fi
            break
        done
    done
    rm -f -- "$output"
    if [[ "$filename" == *.sig && "$reason" == not_found ]]; then
        neko_package_error signature_missing "$name"
    fi
    neko_package_error "$reason" "$name"
}

neko_save_download() (
    # A full cache must not invalidate an otherwise verified update. Only a
    # fully written, rehashed file becomes visible under its content digest.
    set -euo pipefail
    local directory=$1 digest=$2 archive=$3 part
    [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || exit 1
    umask 077
    part=$(mktemp "$directory/.part-XXXXXXXX") || exit 1
    trap 'rm -f -- "$part"' EXIT
    cp -- "$archive" "$part" || exit 1
    printf '%s  %s\n' "$digest" "$part" | sha256sum --status -c - || exit 1
    sync -d "$part" || exit 1
    ln -T -- "$part" "$directory/$digest" || exit 1
    rm -f -- "$part" || exit 1
    sync -f "$directory" || exit 1
)

neko_package_plan() {
    local config=$1 snapshot=$2 cache=$3 work=$4 shared=${5:-}
    local name filename digest repo size signature surplus archive proof origin available
    local -A seen=()
    local -a selection=(-Sup)
    if (( $# > 5 )); then
        if [[ $# == 6 && ( $6 == extra/ristretto || $6 == extra/librewolf ) ]]; then
            selection=(-Sp --needed --noconfirm "$6")
        elif [[ $# == 8 && $6 == extra/flatpak && $7 == extra/xdg-desktop-portal-gtk &&
                $8 == extra/python-gobject && $snapshot == 2026/10/01 ]]; then
            selection=(-Sp --needed --noconfirm "$6" "$7" "$8")
        else
            neko_package_error invalid_plan transaction
        fi
    fi
    pacman --config "$config" "${selection[@]}" --print-format '%n %f %h %r %s %g' > "$work/plan" ||
        neko_package_error plan_failed transaction
    while read -r name filename digest repo size signature surplus; do
        [[ "$name" =~ ^[a-zA-Z0-9@_+.-]+$ && "$name" != . && "$name" != .. &&
           "$filename" == "$name"-*.pkg.tar.* && "$filename" =~ ^[a-zA-Z0-9@_+.~:-]+$ &&
           "$digest" =~ ^[0-9a-f]{64}$ && "$repo" =~ ^(core|extra)$ &&
           "$size" =~ ^(0|[1-9][0-9]{0,11})$ && -z "$surplus" ]] ||
            neko_package_error invalid_plan transaction
        [[ ! -v "seen[$name]" ]] || neko_package_error duplicate_plan "$name"
        seen[$name]=1
        archive="$cache/$filename"
        proof="$archive.sig"
        if [[ -e "$archive" || -L "$archive" ]]; then
            [[ -f "$archive" && ! -L "$archive" ]] || neko_package_error unsafe_cache "$name"
            origin=cache
        elif [[ -n "$shared" && ( -e "$shared/$digest" || -L "$shared/$digest" ) ]]; then
            [[ -f "$shared/$digest" && ! -L "$shared/$digest" ]] || neko_package_error unsafe_cache "$name"
            origin=shared
            archive="$work/package"
            cp -- "$shared/$digest" "$archive" || neko_package_error local_write "$name"
        else
            origin=download
            archive="$work/package"
            available=$(df --output=avail -B1 "$work" | tail -n 1)
            (( available > 512 * 1024 * 1024 )) || neko_package_error space "$name"
            (( size <= available - 512 * 1024 * 1024 )) || neko_package_error space "$name"
            neko_fetch_file "$snapshot" "$repo" "$name" "$filename" "$archive" \
                "$((available - 512 * 1024 * 1024))" "$digest" "$size"
        fi
        printf '%s  %s\n' "$digest" "$archive" | sha256sum --status -c - ||
            neko_package_error "$origin-checksum" "$name"
        if [[ -e "$proof" || -L "$proof" ]]; then
            [[ -f "$proof" && ! -L "$proof" ]] || neko_package_error unsafe_cache "$name"
        else
            proof="$work/signature"
            if [[ -n "$signature" && "$signature" != '(null)' ]]; then
                printf %s "$signature" | base64 -d > "$proof" ||
                    neko_package_error signature_encoding "$name"
            else
                neko_fetch_file "$snapshot" "$repo" "$name" "$filename.sig" "$proof" 1048576
            fi
        fi
        [[ -s "$proof" ]] || neko_package_error signature_missing "$name"
        # Even cached files must pass the detached check. libalpm separately
        # verifies trust and package integrity when consuming the same cache.
        pacman-key --verify "$proof" "$archive" || neko_package_error signature_invalid "$name"
        if [[ "$origin" == download && -n "$shared" ]]; then
            if neko_save_download "$shared" "$digest" "$archive"; then
                printf 'NEKO_PACKAGE_STORED package=%s bytes=%s\n' "$name" "$(stat -c %s -- "$archive")"
            else
                printf 'NEKO_PACKAGE_NOT_STORED package=%s\n' "$name" >&2
            fi
        fi
        if [[ "$proof" == "$work/signature" ]]; then
            mv -T -- "$proof" "$cache/$filename.sig"
        fi
        if [[ "$origin" != cache ]]; then
            mv -T -- "$archive" "$cache/$filename"
        fi
        printf 'NEKO_PACKAGE_VERIFIED package=%s source=%s sha256=%s signature=ok\n' "$name" "$origin" "$digest"
    done < "$work/plan"
}
