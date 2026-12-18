#!/usr/bin/env bash
# Decide what a release ships, and bump Info.plist + pyproject.toml + uv.lock when needed.
#
#   next-version.sh <patch|minor|major> <cask-file>
#
# The version in Info.plist is considered released when its tag v<version>
# exists AND the cask already points at it (with a real sha256): then this
# bumps (CFBundleShortVersionString + pyproject.toml version by the given part,
# CFBundleVersion by one, and refreshes uv.lock) and prints the new version.
# Otherwise it changes nothing and prints the current version so a partially
# completed release finishes cleanly on retry instead of skipping a version.
# Needs the tags fetched. Never commits; the caller does.
set -euo pipefail
cd "$(dirname "$0")/.."

PLIST=shells/mac/Sources/tapebar/Info.plist
PYPROJECT=pyproject.toml
part=${1:?usage: next-version.sh <patch|minor|major> <cask-file>}
cask_file=${2:?usage: next-version.sh <patch|minor|major> <cask-file>}

current=$(plutil -extract CFBundleShortVersionString raw "$PLIST")
build=$(plutil -extract CFBundleVersion raw "$PLIST")
cask=""
cask_sha=""
if [[ -f $cask_file ]]; then
    cask=$(sed -nE 's/^  version "(.*)"/\1/p' "$cask_file")
    cask_sha=$(sed -nE 's/^  sha256 "([0-9a-f]{64})"/\1/p' "$cask_file")
fi

[[ $current =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] \
    || { echo "!! Info.plist version '$current' is not X.Y.Z" >&2; exit 1; }
major=${BASH_REMATCH[1]} minor=${BASH_REMATCH[2]} patch=${BASH_REMATCH[3]}
[[ $build =~ ^[0-9]+$ ]] || { echo "!! CFBundleVersion '$build' is not a number" >&2; exit 1; }

if ! git rev-parse -q --verify "refs/tags/v$current" >/dev/null || [[ $cask != "$current" || -z $cask_sha ]]; then
    echo "$current"
    exit 0
fi

case $part in
    patch) patch=$((patch + 1)) ;;
    minor) minor=$((minor + 1)) patch=0 ;;
    major) major=$((major + 1)) minor=0 patch=0 ;;
    *) echo "!! bump must be patch, minor or major, not '$part'" >&2; exit 1 ;;
esac
next="$major.$minor.$patch"

plutil -replace CFBundleShortVersionString -string "$next" "$PLIST"
plutil -replace CFBundleVersion -string "$((build + 1))" "$PLIST"
python3 - "$PYPROJECT" "$next" <<'PY'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
version = sys.argv[2]
text = path.read_text()
updated, count = re.subn(r'^version = ".*"$', f'version = "{version}"', text, count=1, flags=re.M)
if count != 1:
    sys.exit(f"could not update version in {path}")
path.write_text(updated)
PY
uv lock --quiet
echo "$next"
