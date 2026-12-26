#!/bin/bash
# tools/lotus-typing.sh: writes tests/data/lotus-typing.tsv, what Lotus shows when the names of the catalog and of
# tests/data/site-names.json are typed. Run it after adding an app to the catalog (test_typed_keys.py asks for it). It
# needs g++ and curl, and compiles the engine of Lotus's release, pinned by its checksum, in a temporary folder.
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=7.1.2 SHA256=2b3b304dcf3bb76ea1955828732c7d6fb0848776bafad675d84143a33428ba6b
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
curl -fsSL -o "$work/lotus.tar.gz" "https://github.com/LotusInputMethod/fcitx5-lotus/archive/refs/tags/v$VERSION.tar.gz"
echo "$SHA256  $work/lotus.tar.gz" | sha256sum -c --quiet
mkdir "$work/src"
tar -xzf "$work/lotus.tar.gz" -C "$work/src" --strip-components=1
g++ -std=c++20 -O1 -I"$work/src/lotus" -o "$work/typing" tools/lotus-typing.cpp "$work"/src/lotus/*.cpp "$work"/src/lotus/data/*.cpp
python3 -I - <<'P' | "$work/typing" "$work/src/data/dictionaries/vietnamese.cm.dict" >"$work/out.tsv"
import json
names = [a[k] for a in json.load(open("usr/share/caramos-app-center/catalog.json"))["apps"] for k in ("name", "name_en") if k in a]
names += [a["name"] for a in json.load(open("tests/data/site-names.json"))["apps"]]
print("\n".join(sorted({n.lower() for n in names})))
P
mv "$work/out.tsv" tests/data/lotus-typing.tsv
wc -l tests/data/lotus-typing.tsv
