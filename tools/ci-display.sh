#!/bin/sh
# CI: start one headless X server (Xvfb :99, no window manager) for the tests that show GTK windows, and hand its
# environment to the later steps of the job through $GITHUB_ENV. tests/display_lock.py lets only one test run use it
# at a time. The settings match the private Xvnc display the tests run on at home: X11 and the cairo renderer (no GPU
# on the runner), no accessibility bus, no portals, settings kept in memory.
set -e

display=:99
Xvfb "$display" -screen 0 1400x1000x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &

tries=0
until [ -e /tmp/.X11-unix/X99 ]; do
    tries=$((tries + 1))
    if [ "$tries" -gt 50 ]; then
        echo "Xvfb did not start:" >&2
        cat /tmp/xvfb.log >&2
        exit 1
    fi
    sleep 0.1
done

cat >>"${GITHUB_ENV:?not on GitHub Actions}" <<EOF
DISPLAY=$display
GDK_BACKEND=x11
GSK_RENDERER=cairo
NO_AT_BRIDGE=1
GTK_A11Y=none
ADW_DISABLE_PORTAL=1
GTK_USE_PORTAL=0
GDK_DEBUG=no-portals
GSETTINGS_BACKEND=memory
GIO_USE_VFS=local
EOF
echo "Xvfb is up on $display"
