SHELL := /usr/bin/env bash
.SHELLFLAGS := -euo pipefail -c

PACKAGE := caramos-app-center
VERSION ?=

PY := PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=usr/lib/python3/dist-packages python3
PY_SCRIPTS := usr/bin/caramos-app-center usr/lib/caramos-app-center/caramos-app-center-helper \
	usr/lib/caramos-app-center/caramos-app-center-recipe \
	usr/lib/caramos-app-center/caramos-app-center-dpkg \
	usr/lib/caramos-app-center/caramos-web-app usr/lib/caramos-app-center/caramos-dropbox \
	usr/lib/caramos-app-center/caramos-tailscale usr/share/caramos-app-center/recipes/zalo-full \
	usr/share/caramos-app-center/recipes/exelearning usr/share/caramos-app-center/recipes/anydesk \
	usr/share/caramos-app-center/recipes/vgca-xeonline usr/share/caramos-app-center/recipes/ky-so-da-nang \
	usr/share/caramos-app-center/recipes/chitup-office \
	usr/share/caramos-app-center/recipes/veyon-4-7 usr/share/caramos-app-center/recipes/veyon-4-11 \
	usr/share/caramos-app-center/recipes/ventoy usr/share/caramos-app-center/recipes/waydroid \
	usr/share/caramos-app-center/recipes/lib/https_only.py usr/share/caramos-app-center/recipes/lib/veyon_versions.py \
	usr/lib/caramos-app-center/line/hide-shadows.py
UI_SOURCES := $(sort $(wildcard usr/lib/python3/dist-packages/caramos_app_center/ui/*.py)) \
	usr/lib/python3/dist-packages/caramos_app_center/problem.py usr/lib/python3/dist-packages/caramos_app_center/webview.py \
	usr/lib/python3/dist-packages/caramos_app_center/rowmodel.py usr/lib/python3/dist-packages/caramos_app_center/sources.py \
	usr/lib/python3/dist-packages/caramos_app_center/updates_text.py usr/lib/python3/dist-packages/caramos_app_center/applist_flow.py \
	usr/lib/python3/dist-packages/caramos_app_center/plan.py usr/lib/python3/dist-packages/caramos_app_center/app_requests.py \
	usr/lib/python3/dist-packages/caramos_app_center/app_reports.py usr/lib/python3/dist-packages/caramos_app_center/notify_open.py
DOMAIN := caramos-app-center
CURRENT_VERSION = $(shell dpkg-parsechangelog -S Version)

.PHONY: help compile test pot build changelog check-release check-main release run scan-fixture clean

help:
	@echo 'CaramOS App Center'
	@echo '  make test                 Unit tests'
	@echo '  make run                  Run the UI from the source tree with a simulated helper'
	@echo '  make scan-fixture         Regenerate tests/data/inventory/cinnamon/scan.json'
	@echo '  make build                Build the .deb into dist/'
	@echo '  make pot                  Refresh the translation template and merge it into vi.po'
	@echo '  make changelog VERSION=x  Open a debian/changelog entry for version x (edit it after)'
	@echo '  make release VERSION=x    Test, build and tag vx; pushing the tag publishes it (GitHub Actions)'

# Python byte-compile check and translation catalogs (run by debian/rules too).
compile:
	PYTHONPYCACHEPREFIX="$$(mktemp -d)" python3 -m py_compile $(PY_SCRIPTS) \
		$$(find usr/lib/python3/dist-packages -name '*.py' | sort)
	rm -rf usr/share/locale
	for po in po/$(DOMAIN)/*.po; do \
		lang="$$(basename "$$po" .po)"; \
		mkdir -p "usr/share/locale/$$lang/LC_MESSAGES"; \
		msgfmt --check --output-file="usr/share/locale/$$lang/LC_MESSAGES/$(DOMAIN).mo" "$$po"; \
	done
	@echo '[OK] compiled'

test:
	$(PY) -m unittest discover -s tests -v

pot:
	xgettext --language=Python --from-code=UTF-8 --keyword=_ --keyword=ngettext:1,2 \
		--package-name=$(DOMAIN) --msgid-bugs-address=developer@vietnamlinuxfamily.net \
		-o po/$(DOMAIN)/$(DOMAIN).pot $(UI_SOURCES)
	msgmerge --quiet --update --backup=none --no-fuzzy-matching po/$(DOMAIN)/vi.po po/$(DOMAIN)/$(DOMAIN).pot
	msgattrib --no-obsolete -o po/$(DOMAIN)/vi.po po/$(DOMAIN)/vi.po
	msgattrib --untranslated po/$(DOMAIN)/vi.po | grep -E '^msgid ' || echo '[OK] every message is translated'

build: clean compile
	dpkg-buildpackage -us -uc -b
	mkdir -p dist
	rm -f dist/$(PACKAGE)_*.deb
	cp -f ../$(PACKAGE)_$(CURRENT_VERSION)_all.deb dist/
	@echo "[OK] dist/$(PACKAGE)_$(CURRENT_VERSION)_all.deb"

changelog:
	@test -n '$(VERSION)' || { echo 'Usage: make changelog VERSION=0.2.0' >&2; exit 2; }
	./tools/new-changelog-entry.py '$(VERSION)'

check-release:
	@test -n '$(VERSION)' || { echo 'Usage: make release VERSION=0.2.0' >&2; exit 2; }
	@test '$(CURRENT_VERSION)' = '$(VERSION)' || { echo "debian/changelog is at $(CURRENT_VERSION), not $(VERSION). Run: make changelog VERSION=$(VERSION)" >&2; exit 1; }
	@! grep -q 'Describe the changes' debian/changelog || { echo 'Write the changes into debian/changelog first.' >&2; exit 1; }

# The tag goes on a commit of main, not on a branch that is not merged yet.
check-main:
	@git merge-base --is-ancestor HEAD origin/main || { echo 'This commit is not on origin/main. Merge it, run git fetch origin, and release from main.' >&2; exit 1; }

# GitHub Actions (.github/workflows/release.yml) builds, signs and publishes the tag; CaramOS machines
# install it from the GitHub release within a day.
release: check-release check-main test build
	@git diff --quiet && git diff --cached --quiet || { echo 'Commit the release (debian/changelog) first.' >&2; exit 1; }
	git tag -a 'v$(VERSION)' -m 'CaramOS App Center $(VERSION)'
	@echo "[OK] Tagged v$(VERSION). Publish it: git push origin HEAD v$(VERSION)"

run:
	rm -rf .run-locale && mkdir -p .run-locale/vi/LC_MESSAGES
	msgfmt -o .run-locale/vi/LC_MESSAGES/$(DOMAIN).mo po/$(DOMAIN)/vi.po
	CARAMOS_APP_CENTER_DATA="$$PWD/usr/share/caramos-app-center" CARAMOS_APP_CENTER_FAKE_HELPER=1 \
		CARAMOS_APP_CENTER_FAKE_INVENTORY="$$PWD/tests/data/inventory/cinnamon/scan.json" \
		CARAMOS_APP_CENTER_LOCALEDIR="$$PWD/.run-locale" $(PY) usr/bin/caramos-app-center --wizard

# The scan child's output over the Cinnamon captures (fixed time, no RAM), which `make run` shows.
scan-fixture:
	$(PY) tests/inventory_fixture.py tests/data/inventory/cinnamon/scan.json

clean:
	rm -rf dist usr/share/locale .run-locale debian/.debhelper debian/$(PACKAGE) debian/debhelper-build-stamp debian/files
	find debian -maxdepth 1 \( -name '*.substvars' -o -name '*.debhelper.log' \) -delete
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
