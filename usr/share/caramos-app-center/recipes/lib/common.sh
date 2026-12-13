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

DOWNLOAD_ATTEMPTS=5

# download URL OUTPUT: fetch over HTTPS with retries; reports 0-80 % while downloading.
# A connection cut in the middle ("curl: (56) Recv failure: Connection reset by peer", common with the WPS
# server, tickets H-1091 and H-1096) is not one of the errors curl --retry repeats, so each attempt goes on
# from the bytes already there (-C -).
download() {
    local url="$1" out="$2" total now pid attempt=1 code
    total=$(curl -fsIL --retry 3 --connect-timeout 30 "$url" \
        | tr -d '\r' | awk 'tolower($1)=="content-length:" {v=$2} END {print v+0}')
    rm -f "$out"
    while :; do
        code=0
        curl -fL --retry 3 --connect-timeout 30 --silent --show-error -C - -o "$out" "$url" &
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

# install_deb FILE: install a downloaded package and its dependencies (80-100 %).
install_deb() {
    progress 82
    apt_retry "${APT_GET[@]}" install -y "$1"
    progress 100
}

remove_packages() {
    "${APT_GET[@]}" remove -y "$@"
}

require_action() {
    case "${1:-}" in
        install|remove) ;;
        *) echo "usage: $0 install|remove" >&2; exit 2 ;;
    esac
}
