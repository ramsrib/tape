#!/usr/bin/env bash
# tape release — the whole pipeline, atomically:
#   build → sign → notarize → staple → zip (+ python dist) → GitHub release → tap bump
# Fails loudly at any step; never leaves the release asset and the cask out of sync.
# Needs: NOTARY_* (from .env on a Mac, or secrets in CI), a Developer ID
# identity in the keychain, gh authenticated, a tap checkout
# ($TAP, default ~/Projects/active/homebrew-tap).
# VERIFY=1 stops after the signed, notarized zip: nothing published, no tag,
# no cask bump (the workflow's verify mode; useful after renewing secrets).
# Runs from a Mac or from .github/workflows/release.yml.
set -euo pipefail
cd "$(dirname "$0")/.."

[[ -z $(git status --porcelain) ]] || { echo "!! working tree not clean"; exit 1; }
if [[ -f .env ]]; then set -a; source ./.env; set +a; fi
KEY="${NOTARY_KEY_PATH/#\~/$HOME}"
[[ -f $KEY ]] || { echo "!! notary key missing: $KEY"; exit 1; }

VERSION=$(plutil -extract CFBundleShortVersionString raw shells/mac/Sources/tapebar/Info.plist)
echo "== releasing tape $VERSION"

# Never publish an ad-hoc build: macOS would treat it as a different app.
grep -q '"Developer ID Application' <<<"$(security find-identity -v -p codesigning)" \
    || { echo "!! no Developer ID Application identity in the keychain"; exit 1; }

TAP="${TAP:-$HOME/Projects/active/homebrew-tap}"
if [[ ${VERIFY:-} != 1 ]]; then
    [[ -f "$TAP/Casks/tape.rb" ]] || { echo "!! tap cask missing: $TAP/Casks/tape.rb"; exit 1; }
fi

make app

rm -rf dist
mkdir -p dist
ditto -c -k --keepParent /Applications/Tape.app dist/Tape-notarize.zip
xcrun notarytool submit dist/Tape-notarize.zip \
    --key "$KEY" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER" \
    --wait | tee /tmp/tape-notary.log
grep -q "status: Accepted" /tmp/tape-notary.log || { echo "!! notarization rejected"; exit 1; }
xcrun stapler staple /Applications/Tape.app
rm dist/Tape-notarize.zip

ZIP="dist/Tape-$VERSION-darwin-arm64.zip"  # MLX engine is Apple Silicon-only
ditto -c -k --keepParent /Applications/Tape.app "$ZIP"
SHA=$(shasum -a 256 "$ZIP" | cut -d' ' -f1)

uv build --no-sources --out-dir dist
WHL="dist/tape-$VERSION-py3-none-any.whl"
SDIST="dist/tape-$VERSION.tar.gz"

if [[ ${VERIFY:-} == 1 ]]; then
    echo "== verified v$VERSION: signed, notarized, stapled; nothing published"
    echo "   $ZIP  sha256: $SHA"
    exit 0
fi

NOTES="Signed and notarized Tape.app (includes bundled \`tapecap\` helper) plus Python engine distributions.

Install: \`brew install --cask ramsrib/tap/tape\` — or download the zip, drag Tape.app to /Applications, and set up the engine per the README."

if gh release view "v$VERSION" >/dev/null 2>&1; then
    gh release upload "v$VERSION" "$ZIP" "$WHL" "$SDIST" --clobber
else
    printf '%s\n' "$NOTES" | gh release create "v$VERSION" "$ZIP" "$WHL" "$SDIST" \
        --target "$(git rev-parse HEAD)" \
        --title "tape $VERSION" \
        --notes-file -
fi

sed -i '' \
    -e "s/^  version \".*\"/  version \"$VERSION\"/" \
    -e "s/^  sha256 .*/  sha256 \"$SHA\"/" \
    "$TAP/Casks/tape.rb"
(cd "$TAP" && brew style Casks/tape.rb \
    && git add Casks/tape.rb && git commit -m "tape $VERSION" && git push)

echo "== released v$VERSION"
echo "   asset: Tape-$VERSION-darwin-arm64.zip  sha256: $SHA"
echo "   cask bumped and pushed — brew users get it on next brew update"
