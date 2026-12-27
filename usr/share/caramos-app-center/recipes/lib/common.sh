# Shared helpers for CaramOS App Center recipes. Sourced, not executed.
#
# Recipes run as root through caramos-app-center-helper with one argument, install or remove.
# Lines "PROGRESS <0-100>" on stdout become the progress bar; every other line goes to the log.

set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

APT_GET=(apt-get -o DPkg::Lock::Timeout=600 -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)

WORK_DIR="$(mktemp -d /tmp/caramos-app-center.XXXXXX)"
trap 'rm -rf "$WORK_DIR"' EXIT

progress() {
    echo "PROGRESS $1"
}

APT_SOURCES=/etc/apt/sources.list.d
MS_FONT=/usr/share/fonts/truetype/msttcorefonts/Times_New_Roman.ttf
WPS_FONT_NAMES=/etc/fonts/conf.d/09-caramos-wps-font-names.conf
DOWNLOAD_ATTEMPTS=5
# Every download of a shell recipe: https only, also where a server sends it on to (as recipe_kinds/system.py).
HTTPS_ONLY=(--proto =https --proto-redir =https)
# A download that stands still (below 1 KB a second for two minutes) ends, and the next attempt goes on from there: the
# WPS server kept a connection open for 8 minutes without a byte. --retry-max-time: curl's own retries count that as one.
NOT_STANDING_STILL=(--speed-limit 1024 --speed-time 120 --retry-max-time 60)

# download URL OUTPUT: fetch over HTTPS with retries; reports 0-80 % while downloading.
# A connection cut in the middle ("curl: (56) Recv failure: Connection reset by peer", common with the WPS
# server, tickets H-1091 and H-1096) is not one of the errors curl --retry repeats, so each attempt goes on
# from the bytes already there (-C -).
download() {
    local url="$1" out="$2" total now pid attempt=1 code
    # Only for the progress bar: when this fails, the download below says why, or works all the same.
    total=$(curl -fsIL "${HTTPS_ONLY[@]}" --retry 3 --connect-timeout 30 --max-time 60 --retry-max-time 60 "$url" \
        | tr -d '\r' | awk 'tolower($1)=="content-length:" {v=$2} END {print v+0}') || total=0
    rm -f "$out"
    while :; do
        code=0
        curl -fL "${HTTPS_ONLY[@]}" --retry 3 --connect-timeout 30 "${NOT_STANDING_STILL[@]}" \
            --silent --show-error -C - -o "$out" "$url" &
        pid=$!
        while kill -0 "$pid" 2>/dev/null; do
            if [ "${total:-0}" -gt 0 ]; then
                now=$(stat -c %s "$out" 2>/dev/null || echo 0)
                progress $(( now * 80 / total ))
            fi
            sleep 1
        done
        wait "$pid" || code=$?
        [ "$code" -eq 0 ] && return 0
        # 1: curl does not use the address the server sent it on to (HTTPS_ONLY). Another try gives the same answer.
        if [ "$code" -eq 1 ]; then
            echo "The download was sent on to an address without https, so it was stopped. Try again later." >&2
            return 1
        fi
        if [ "$attempt" -ge "$DOWNLOAD_ATTEMPTS" ]; then
            return "$code"
        fi
        # 33: the server cannot resume; start over.
        [ "$code" -eq 33 ] && rm -f "$out"
        echo "Download interrupted (curl exit $code), trying again ($attempt/$DOWNLOAD_ATTEMPTS)"
        attempt=$((attempt + 1))
        sleep $((attempt * 3))
    done
}

# apt_retry COMMAND...: an apt-get install. When it failed because apt's package lists are out of date (on a
# computer whose lists are a week old, a version Ubuntu replaced is gone: 404), the lists are read again and it runs
# once more. apt-get downloads everything before dpkg starts, so the failed run changed nothing.
apt_retry() {
    local log="$WORK_DIR/apt.log" code=0
    "$@" 2>&1 | tee "$log" || code=$?
    [ "$code" -eq 0 ] && return 0
    if grep -qE 'Failed to fetch|Unable to fetch some archives|Unable to locate package|has no installation candidate|Hash Sum mismatch|File has unexpected size' "$log"; then
        echo "apt's package lists are out of date; reading them again (apt-get update)"
        "${APT_GET[@]}" update || echo "apt-get update reported errors; going on with the lists it has"
        "$@"
        return
    fi
    return "$code"
}

# check_deb FILE PACKAGE: the download is the package the recipe is for (as recipe_kinds/install.py).
check_deb() {
    local name
    name=$(dpkg-deb --field "$1" Package 2>/dev/null) || name=
    if [ "$name" != "$2" ]; then
        echo "The download is not the package $2 (${name:-not a package}). Try again later." >&2
        return 1
    fi
}

# check_sha256 FILE SHA256: for a file with a fixed version.
check_sha256() {
    if ! echo "$2  $1" | sha256sum --check --status; then
        echo "The developer now sends another file than the one this App Center knows. Wait for the next App Center, then try again." >&2
        return 1
    fi
}

# install_deb FILE PACKAGE: install a downloaded package, when it is PACKAGE, and its dependencies (80-100 %).
install_deb() {
    check_deb "$1" "$2"
    progress 82
    apt_retry "${APT_GET[@]}" install -y "$1"
    progress 100
}

# purge_browser PACKAGE NAME: remove a browser whose own scripts take its apt repository (NAME.sources) and key
# (NAME.gpg) away only on purge. When another source of apt uses that key, both stay: apt-get update would fail there.
purge_browser() {
    local others
    others=$(grep -lsF "/usr/share/keyrings/$2.gpg" "$APT_SOURCES"/* "$APT_SOURCES/../sources.list" \
        | grep -vxF "$APT_SOURCES/$2.sources") || true
    if [ -n "$others" ]; then
        echo "Another apt source uses the key $2.gpg: the key and the repository stay"
        remove_packages "$1"
    else
        "${APT_GET[@]}" purge -y "$1"
    fi
}

remove_packages() {
    "${APT_GET[@]}" remove -y "$@"
}

# wps_font_names: WPS Office does not ask fontconfig which font stands in for a missing one: it showed Times New Roman,
# Arial and Calibri in DejaVu Sans, whose lines break elsewhere. While WPS is there, the fonts of the same widths carry
# those names too. Microsoft's own fonts, when somebody has them from the App Center, come first.
wps_font_names() {
    local pair
    rm -f "$WPS_FONT_NAMES"
    if [ "$(dpkg-query -W -f='${db:Status-Status}' wps-office 2>/dev/null)" = installed ]; then
        {
            echo '<?xml version="1.0"?>'
            echo '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">'
            echo '<!-- Written by the CaramOS App Center for WPS Office; goes when WPS Office is removed there. -->'
            echo '<fontconfig>'
            for pair in "Carlito=Calibri" "Liberation Serif=Times New Roman" "Liberation Sans=Arial" "Liberation Mono=Courier New"; do
                [ "$pair" = "Carlito=Calibri" ] || [ ! -e "$MS_FONT" ] || continue
                echo "<match target=\"scan\"><test name=\"family\"><string>${pair%=*}</string></test>"
                echo "<edit name=\"family\" mode=\"append\"><string>${pair#*=}</string></edit></match>"
            done
            echo '</fontconfig>'
        } > "$WPS_FONT_NAMES"
        chmod 644 "$WPS_FONT_NAMES"
    fi
    fc-cache -f >/dev/null 2>&1 || true
}

require_action() {
    case "${1:-}" in
        install|remove) ;;
        *) echo "usage: $0 install|remove" >&2; exit 2 ;;
    esac
}
