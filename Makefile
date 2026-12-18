# tape — common entry points. `make app` installs the menu-bar app;
# targets stay stable while the implementation behind them changes.

.PHONY: help setup lint test swift-test swift-build check config bar app kill release release-verify release-local

# Auto-detect a Developer ID cert; fall back to ad-hoc signing.
SIGN_ID ?= $(shell security find-identity -v -p codesigning 2>/dev/null | awk -F'"' '/Developer ID Application/{print $$2; exit}')
ifeq ($(strip $(SIGN_ID)),)
SIGN_ID = -
endif

help:
	@grep -E '^[a-z-]+:.*#' Makefile | awk -F':.*# ' '{printf "  make %-15s %s\n", $$1, $$2}'

setup: # install engine deps (local backend + dev tools included)
	uv sync --extra local

lint: # ruff lint checks on engine and tests
	uv run --no-sync ruff check tape/ tests/

test: # engine + CLI + invariant unit tests
	uv run --no-sync pytest -q

swift-test: # Swift unit tests (TapeCapCore + TapeBarCore; no hardware/UI needed)
	cd shells/mac && swift test

swift-build: # release-build Swift shells without installing (safe mid-recording)
	cd shells/mac && swift build -c release

check: lint test swift-test swift-build # full verification gate (safe to run mid-recording)

config: # show effective config + profiles
	uv run --no-sync tape config

bar: # build + run the menu-bar app from the terminal (dev loop)
	cd shells/mac && swift build && .build/debug/tapebar

app: # bundle Tape.app (with tapecap helper), sign, install (refuses mid-recording)
	@if pgrep -x tapecap >/dev/null; then \
		echo "a recording is in progress (tapecap running) — installing now would kill it and"; \
		echo "break the recorder binary under it. Stop the recording first."; exit 1; fi
	@./scripts/check-install.sh "$(SIGN_ID)"
	# Remove cached tapebar binary if Info.plist is newer so embedded __info_plist never goes stale
	@if [ -f shells/mac/.build/release/tapebar ] && [ shells/mac/Sources/tapebar/Info.plist -nt shells/mac/.build/release/tapebar ]; then \
		rm -f shells/mac/.build/release/tapebar; fi
	cd shells/mac && swift build -c release
	@if pgrep -x tapecap >/dev/null; then \
		echo "a recording started during the build — not installing. Stop it first."; exit 1; fi
	rm -rf /Applications/Tape.app
	mkdir -p /Applications/Tape.app/Contents/MacOS
	mkdir -p /Applications/Tape.app/Contents/Helpers
	mkdir -p /Applications/Tape.app/Contents/Resources
	cp shells/mac/.build/release/tapebar /Applications/Tape.app/Contents/MacOS/tapebar
	cp shells/mac/.build/release/tapecap /Applications/Tape.app/Contents/Helpers/tapecap
	cp shells/mac/Sources/tapebar/Info.plist /Applications/Tape.app/Contents/Info.plist
	cp shells/mac/icon/AppIcon.icns /Applications/Tape.app/Contents/Resources/AppIcon.icns
	codesign --force --options runtime \
		--entitlements shells/mac/Entitlements.plist \
		--sign "$(SIGN_ID)" /Applications/Tape.app/Contents/Helpers/tapecap
	codesign --force --options runtime \
		--entitlements shells/mac/Entitlements.plist \
		--sign "$(SIGN_ID)" /Applications/Tape.app
	# stage + rename signed helper to ~/.tape/bin/tapecap (new inode avoids SIGKILL)
	mkdir -p ~/.tape/bin
	cp /Applications/Tape.app/Contents/Helpers/tapecap ~/.tape/bin/.tapecap.new
	mv -f ~/.tape/bin/.tapecap.new ~/.tape/bin/tapecap
	@codesign --verify --deep /Applications/Tape.app && echo "signed ✔  →  open /Applications/Tape.app"

kill: # quit tapebar (refuses while a recording is in progress)
	@if pgrep -x tapecap >/dev/null; then \
		echo "a recording is in progress — stop it from the menu bar first"; exit 1; fi
	@pkill -x tapebar && echo "killed" || echo "no tapebar running"

BUMP ?= patch
release: # release from GitHub: bump version (BUMP=patch|minor|major), sign, notarize, publish, cask
	./scripts/gh-release.sh $(BUMP)

release-verify: # GitHub dry run: sign + notarize the current version, publish nothing
	./scripts/gh-release.sh --verify

release-local: # fallback: release the current version from this Mac (Developer ID + .env)
	./scripts/release.sh
