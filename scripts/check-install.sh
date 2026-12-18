#!/usr/bin/env bash
# Guard for `make app`: refuse to replace /Applications/Tape.app with a build
# whose signature macOS treats as a different app. Microphone, System Audio
# Recording Only, and Documents grants are tied to the signing team, so an
# ad-hoc build (no Developer ID on this Mac) or another team's build re-prompts
# for every permission and silently replaces a brew-installed release.
#
#   check-install.sh <sign-id>     sign-id as passed to codesign ("-" = ad-hoc)
#   ALLOW_RESIGN=1 make app        override, when you mean it
set -euo pipefail

APP=/Applications/Tape.app
SIGN_ID=$1

[[ ${ALLOW_RESIGN:-} == 1 ]] && exit 0

refuse() {
    echo "!! make app: refusing to replace $APP" >&2
    echo "   $1" >&2
    if brew list --cask tape >/dev/null 2>&1; then
        echo "   It is the Homebrew release (tape $(brew list --cask --versions tape | awk '{print $2}'))." >&2
    fi
    echo "   Use 'make bar' to run a dev build from the terminal, release from a Mac with" >&2
    echo "   the Developer ID, or override with ALLOW_RESIGN=1 make app." >&2
    exit 1
}

# Team of the identity we're about to sign with: "Developer ID Application: Name (TEAM)".
new_team=""
[[ $SIGN_ID != "-" ]] && new_team=$(sed -nE 's/.*\(([A-Z0-9]{10})\)$/\1/p' <<<"$SIGN_ID")

# Team of whatever is installed now ("not set" for ad-hoc, empty when absent).
old_team=""
if [[ -d $APP ]]; then
    if ! sig_info=$(codesign -dv "$APP" 2>&1); then
        refuse "Installed app signature could not be inspected (unsigned or damaged)."
    fi
    old_team=$(sed -n 's/^TeamIdentifier=//p' <<<"$sig_info")
fi

if [[ -z $new_team ]]; then
    # Nothing installed: an ad-hoc dev install harms nothing.
    [[ -z $old_team ]] && exit 0
    refuse "No Developer ID on this Mac: the build would be ad-hoc signed, and macOS would re-ask for Microphone, System Audio Recording Only, and Documents permissions."
fi

if [[ -n $old_team && $old_team != "not set" && $old_team != "$new_team" ]]; then
    refuse "Installed app is signed by team $old_team; this build would be $new_team."
fi
