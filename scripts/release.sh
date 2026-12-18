#!/usr/bin/env bash
# tape release — the whole pipeline, atomically:
#   build → sign → notarize → staple → zip (+ python dist) → GitHub release → tap bump
# Fails loudly at any step; never leaves the release asset and the cask out of sync.
# Needs: NOTARY_* (from $TAPE_RELEASE_ENV / ~/.tape/release.env on a Mac, or secrets in CI),
# a Developer ID identity in the keychain, gh authenticated, and a clean tap checkout
# ($TAP, default ../homebrew-tap).
# VERIFY=1 stops after the signed, notarized zip: nothing published, no tag,
# no cask bump (the workflow's verify mode; useful after renewing secrets).
# Runs from a Mac or from .github/workflows/release.yml.
set -euo pipefail
cd "$(dirname "$0")/.."

REPO=ramsrib/tape

[[ -z $(git status --porcelain) ]] || { echo "!! working tree not clean" >&2; exit 1; }

ENV_FILE="${TAPE_RELEASE_ENV:-$HOME/.tape/release.env}"
if [[ -f $ENV_FILE ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
elif [[ -f .env ]]; then
    set -a
    source ./.env
    set +a
fi

KEY="${NOTARY_KEY_PATH/#\~/$HOME}"
[[ -f $KEY ]] || { echo "!! notary key missing: $KEY" >&2; exit 1; }

VERSION=$(plutil -extract CFBundleShortVersionString raw shells/mac/Sources/tapebar/Info.plist)
HEAD_SHA=$(git rev-parse HEAD)
echo "== releasing tape $VERSION ($HEAD_SHA)"

# Never publish an ad-hoc build: macOS would treat it as a different app.
grep -q '"Developer ID Application' <<<"$(security find-identity -v -p codesigning)" \
    || { echo "!! no Developer ID Application identity in the keychain" >&2; exit 1; }

TAP="${TAP:-$(cd .. && pwd)/homebrew-tap}"
if [[ ${VERIFY:-} != 1 ]]; then
    [[ -f "$TAP/Casks/tape.rb" ]] || { echo "!! tap cask missing: $TAP/Casks/tape.rb" >&2; exit 1; }
    [[ -z $(git -C "$TAP" status --porcelain) ]] || { echo "!! tap checkout not clean: $TAP" >&2; exit 1; }
    tap_branch=$(git -C "$TAP" branch --show-current)
    [[ $tap_branch == main ]] || { echo "!! tap checkout must be on main, not '$tap_branch'" >&2; exit 1; }
fi

# If tag v$VERSION already exists, refuse to publish a different commit under it.
if git rev-parse -q --verify "refs/tags/v$VERSION" >/dev/null; then
    TAG_SHA=$(git rev-list -n 1 "refs/tags/v$VERSION")
    if [[ $TAG_SHA != "$HEAD_SHA" ]]; then
        echo "!! tag v$VERSION already exists at $TAG_SHA, but HEAD is $HEAD_SHA" >&2
        echo "   Refusing to overwrite assets for an existing tag with a different commit." >&2
        exit 1
    fi
fi

ZIP_NAME="Tape-$VERSION-darwin-arm64.zip"
rm -rf dist
mkdir -p dist

# If this exact release already has the published ZIP, reuse its exact bytes and
# checksum so a tap-push retry never changes the published ZIP sha256.
reused_zip=0
if [[ ${VERIFY:-} != 1 ]] && gh release view "v$VERSION" -R "$REPO" >/dev/null 2>&1; then
    if gh release download "v$VERSION" -R "$REPO" -p "$ZIP_NAME" -D dist >/dev/null 2>&1; then
        reused_zip=1
        ZIP="dist/$ZIP_NAME"
        SHA=$(shasum -a 256 "$ZIP" | cut -d' ' -f1)
        echo "== reusing published $ZIP_NAME (sha256: $SHA)"
    fi
fi

if [[ $reused_zip -eq 0 ]]; then
    make app

    # Verify embedded Info.plist version in the binary matches Contents/Info.plist
    APP_PLIST_VER=$(plutil -extract CFBundleShortVersionString raw /Applications/Tape.app/Contents/Info.plist)
    [[ $APP_PLIST_VER == "$VERSION" ]] || { echo "!! Tape.app Info.plist version mismatch ($APP_PLIST_VER != $VERSION)" >&2; exit 1; }

    ditto -c -k --keepParent /Applications/Tape.app dist/Tape-notarize.zip
    xcrun notarytool submit dist/Tape-notarize.zip \
        --key "$KEY" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER" \
        --wait | tee /tmp/tape-notary.log
    grep -q "status: Accepted" /tmp/tape-notary.log || { echo "!! notarization rejected" >&2; exit 1; }
    xcrun stapler staple /Applications/Tape.app
    rm dist/Tape-notarize.zip

    ZIP="dist/$ZIP_NAME"  # MLX engine is Apple Silicon-only
    ditto -c -k --keepParent /Applications/Tape.app "$ZIP"
    SHA=$(shasum -a 256 "$ZIP" | cut -d' ' -f1)

    uv build --no-sources --python 3.12 --out-dir dist
    WHL="dist/tape-$VERSION-py3-none-any.whl"
    SDIST="dist/tape-$VERSION.tar.gz"

    # Guard against accidental secret or build-cache leakage into the sdist
    if tar -tzf "$SDIST" | grep -Eq '(^|/)\.env$|(^|/)homebrew-tap/|(^|/)shells/mac/\.build/|(^|/)debug/'; then
        echo "!! sdist contains disallowed files:" >&2
        tar -tzf "$SDIST" | grep -E '(^|/)\.env$|(^|/)homebrew-tap/|(^|/)shells/mac/\.build/|(^|/)debug/' >&2
        exit 1
    fi

    if [[ ${VERIFY:-} == 1 ]]; then
        echo "== verified v$VERSION: signed, notarized, stapled; nothing published"
        echo "   $ZIP  sha256: $SHA"
        exit 0
    fi

    NOTES="Signed and notarized Tape.app (includes bundled \`tapecap\` helper) plus Python engine distributions.

Install: \`brew install --cask ramsrib/tap/tape\` — or download the zip, drag Tape.app to /Applications, and set up the engine per the README."

    if gh release view "v$VERSION" -R "$REPO" >/dev/null 2>&1; then
        gh release upload "v$VERSION" -R "$REPO" "$ZIP" "$WHL" "$SDIST" --clobber
    else
        printf '%s\n' "$NOTES" | gh release create "v$VERSION" "$ZIP" "$WHL" "$SDIST" \
            -R "$REPO" \
            --target "$HEAD_SHA" \
            --title "tape $VERSION" \
            --notes-file -
    fi
fi

python3 - "$TAP/Casks/tape.rb" "$VERSION" "$SHA" <<'PY'
import re
import sys
from pathlib import Path

path, version, sha = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = path.read_text()
text, n_ver = re.subn(r'^  version ".*"$', f'  version "{version}"', text, flags=re.M)
text, n_sha = re.subn(r'^  sha256 .*$', f'  sha256 "{sha}"', text, flags=re.M)
if n_ver != 1 or n_sha != 1:
    sys.exit(f"expected 1 version and 1 sha256 stanza in {path} (updated {n_ver}, {n_sha})")
path.write_text(text)
PY

(
    cd "$TAP"
    brew style Casks/tape.rb
    if [[ -n $(git status --porcelain Casks/tape.rb) ]]; then
        git add Casks/tape.rb
        git commit -m "tape $VERSION" -- Casks/tape.rb
        git push origin HEAD:main
    fi
)

echo "== released v$VERSION"
echo "   asset: $ZIP_NAME  sha256: $SHA"
echo "   cask bumped and pushed — brew users get it on next brew update"
