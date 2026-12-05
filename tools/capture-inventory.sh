#!/bin/bash
# capture-inventory.sh OUT_DIR: copy what the App Center's inventory reads on this computer into OUT_DIR, as test
# fixtures (tests/data/inventory/<edition>/). Runs as the normal user, never with sudo, and changes nothing.
# The account name and the host name are replaced by "user" and "caramos" in every file.
set -u
out=${1:?usage: capture-inventory.sh OUT_DIR}
rm -rf "$out"
mkdir -p "$out"
cd "$out" || exit 1
me=$(id -un)
host=$(hostname)
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
export DBUS_SESSION_BUS_ADDRESS=${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}

# The exact format pkgdb.DPKG_FORMAT uses.
dpkg-query -W -f='${Package}\t${source:Package}\t${Version}\t${Architecture}\t${Installed-Size}\t${Essential}\t${Priority}\t${Section}\t${db:Status-Status}\t${binary:Summary}\n' > dpkg-query.txt
cp /var/lib/apt/extended_states extended_states 2>/dev/null || : > extended_states
if [ -r /var/log/installer/initial-status.gz ]; then
  zcat /var/log/installer/initial-status.gz | grep -E '^(Package|Status):|^$' > initial-status.txt
fi
cp /var/log/apt/history.log history.log 2>/dev/null || true

# Files the classifier asks dpkg about: launchers, autostart entries and units (both /lib and /usr/lib spellings,
# since dpkg records whichever the package shipped).
paths=$(
  ls -d /usr/share/applications/*.desktop /usr/local/share/applications/*.desktop /etc/xdg/autostart/*.desktop 2>/dev/null
  for d in /usr/lib/systemd/system /usr/lib/systemd/user /etc/systemd/system; do
    for f in "$d"/*.service "$d"/*.timer; do
      [ -e "$f" ] || continue
      echo "$f"
      case $f in /usr/lib/*) echo "${f#/usr}" ;; esac
    done
  done
)
# dpkg-query -S exits 1 when some path has no owner; the found ones are still printed.
printf '%s\n' "$paths" | xargs -d '\n' dpkg-query -S -- 2>/dev/null > owners.txt || true

props=Id,Description,LoadState,ActiveState,SubState,UnitFileState,FragmentPath,Result,ActiveEnterTimestamp
systemctl show '*.service' '*.timer' -p "$props" --no-pager > systemctl-show.txt 2> systemctl-show.err || true
systemctl --user show '*.service' '*.timer' -p "$props" --no-pager > systemctl-user-show.txt 2> systemctl-user-show.err || true
systemctl list-unit-files --type=service,timer --no-legend --no-pager > unit-files.txt 2>/dev/null || true
systemctl --user list-unit-files --type=service,timer --no-legend --no-pager > unit-files-user.txt 2>/dev/null || true

# The App Center runs flatpak with C numbers and times (sizes like "1.1 GB", ISO-like dates), as captured here.
cols=application,name,version,branch,installation,origin,size
export LC_NUMERIC=C LC_TIME=C
flatpak list --app --columns=$cols > flatpak-apps.txt 2>/dev/null || true
flatpak list --runtime --columns=$cols > flatpak-runtimes.txt 2>/dev/null || true
flatpak history --columns=time,change,application,branch,installation > flatpak-history.txt 2>/dev/null || true
unset LC_NUMERIC LC_TIME

# Launchers and autostart entries, under their real paths, with other languages' Name/Comment/... lines dropped to
# keep the fixtures small (the [vi] and [vi_VN] ones stay).
slim() {
  sed -E '/^(Name|GenericName|Comment|Keywords|X-GNOME-FullName|X-[A-Za-z-]+-Name)\[[^]]*\]=/{/\[(vi|vi_VN)\]=/!d}' "$1"
}
copy_dir() {  # copy_dir SRC DEST_UNDER_OUT
  [ -d "$1" ] || return 0
  mkdir -p "$2"
  find -L "$1" -maxdepth 2 -name '*.desktop' -type f 2>/dev/null | while read -r f; do
    rel=${f#"$1"/}
    mkdir -p "$2/$(dirname "$rel")"
    slim "$f" > "$2/$rel"
  done
}
copy_dir /usr/share/applications launchers/usr/share/applications
copy_dir /usr/local/share/applications launchers/usr/local/share/applications
copy_dir /var/lib/flatpak/exports/share/applications launchers/var/lib/flatpak/exports/share/applications
copy_dir "$HOME/.local/share/applications" launchers/home/.local/share/applications
copy_dir "$HOME/.local/share/flatpak/exports/share/applications" launchers/home/.local/share/flatpak/exports/share/applications
copy_dir /etc/xdg/autostart autostart
copy_dir "$HOME/.config/autostart" autostart-user

# Program files of packages that were not there when the computer was installed.
if [ -s initial-status.txt ]; then
  awk '/^Package: /{print $2}' initial-status.txt | sort -u > .baseline
  awk -F'\t' '$9=="installed"{print $1 "\t" $4}' dpkg-query.txt | sort > .installed
  while IFS=$'\t' read -r pkg arch; do
    grep -qx "$pkg" .baseline && continue
    for list in /var/lib/dpkg/info/"$pkg".list /var/lib/dpkg/info/"$pkg:$arch".list; do
      [ -r "$list" ] || continue
      grep -E '^/(usr/)?s?bin/[^/]+$' "$list" | sed "s|^|$pkg\t|"
    done
  done < .installed > program-files.txt
  rm -f .baseline .installed
fi

session_env() {  # the desktop session's value of $1, from its main process
  for p in cinnamon xfce4-session xfce4-panel; do
    pid=$(pgrep -u "$me" -x "$p" | head -1)
    [ -n "$pid" ] && tr '\0' '\n' < "/proc/$pid/environ" | sed -n "s/^$1=//p" && return 0
  done
}
{
  echo "uname -r: $(uname -r)"
  echo "locale: $(locale 2>/dev/null | grep -E '^(LANG|LC_TIME|LC_NUMERIC|LC_MESSAGES)=' | tr '\n' ' ')"
  echo "XDG_CURRENT_DESKTOP: $(session_env XDG_CURRENT_DESKTOP)"
  echo "groups: $(id -nG)"
  for f in /var/log/installer/initial-status.gz /var/log/apt/history.log /var/log/dpkg.log; do
    stat -c 'mode: %a %U %G %n' "$f" 2>/dev/null || echo "missing: $f"
  done
  if journalctl -u cron -n 1 --no-pager >/dev/null 2>&1 && [ -n "$(journalctl -u cron -n 1 --no-pager -q 2>/dev/null)" ]; then
    echo "journal readable as this user: yes"
  else
    echo "journal readable as this user: no"
  fi
  echo "systemctl show glob: $(grep -c '^Id=' systemctl-show.txt) system units, $(grep -c '^Id=' systemctl-user-show.txt) user units"
  echo "apt-mark showmanual: $(apt-mark showmanual 2>/dev/null | wc -l)"
  echo "installed packages: $(awk -F'\t' '$9=="installed"' dpkg-query.txt | wc -l)"
  dpkg-query -W -f='version: ${Package} ${Version}\n' caramos-ota caramos-app-center 2>/dev/null
} > facts.txt
rm -f systemctl-show.err systemctl-user-show.err

# Nothing personal leaves the machine.
find . -type f -print0 | xargs -0 sed -i -e "s#/home/$me\b#/home/user#g" -e "s#\b$me (\([0-9]*\))#user (\1)#g" \
  -e "s#\b$host\b#caramos#g" -e "s#user-$(id -u)\.slice#user-1000.slice#g" -e "s#@$me\.service#@user.service#g" \
  -e "s#\bfor $me\b#for user#g" -e "s#^groups: $me #groups: user #"
echo "captured into $out: $(find . -type f | wc -l) files, $(du -sh . | cut -f1)"
