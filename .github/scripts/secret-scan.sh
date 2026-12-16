#!/usr/bin/env bash
# The secret scan behind .github/workflows/secret-scan.yml: gitleaks over the commits this
# change adds to a base branch, with the rules in .gitleaks.toml.
#
#     BASE=<base branch> bash .github/scripts/secret-scan.sh
#
# Exit 0 only when the scanner read the commits and found nothing. Needs git and Docker.
#
# Known limit: the rules read text as UTF-8. A secret in a UTF-16 file, or inside an archive
# or another binary format, is not found.
#
# tests/test_secret_scan_workflow.py runs this script against a fake `docker`.
set -euo pipefail

: "${BASE:?set BASE to the branch this change is compared with}"
# Pinned by digest (root CLAUDE.md §0).
IMAGE="ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f"

repo="$(git rev-parse --show-toplevel)"
# If the base cannot be found the check FAILS rather than passing unscanned.
if ! git -C "$repo" rev-parse --verify --quiet "origin/${BASE}^{commit}" >/dev/null; then
  echo "::error::could not find origin/${BASE}, so the commits of this change were not scanned."
  exit 1
fi
# The scanner always reads a .gitleaksignore file from the repository root. Such a file
# switches findings off by fingerprint, with no reason given, so the check refuses to run
# with one.
if [ -e "$repo/.gitleaksignore" ]; then
  echo "::error::.gitleaksignore is not used in this repository. Put a false positive in .gitleaks.toml as an allowlist entry, with the reason."
  exit 1
fi
# The rules come from the base branch, never from the change being scanned: a change that
# adds an allowlist entry, or switches a rule off, must not be able to hide its own secret.
# A change to .gitleaks.toml therefore takes effect for the pull requests after it merges.
cfg_dir="$(mktemp -d)"
log="$(mktemp)"
trap 'rm -rf "$cfg_dir" "$log"' EXIT
if ! git -C "$repo" show "origin/${BASE}:.gitleaks.toml" >"$cfg_dir/gitleaks.toml"; then
  echo "::error::could not read .gitleaks.toml from origin/${BASE}, so the commits of this change were not scanned."
  exit 1
fi
echo "scanning $(git -C "$repo" rev-list --count "origin/${BASE}..HEAD") commit(s) that this change adds to origin/${BASE}."

# What git is asked for, here and in the scanner (which runs `git log -p -U0` with them):
# - Commit by commit, so a key that one commit adds and a later one removes is still found.
# - --remerge-diff makes git show what a merge commit changed beyond the automatic merge (a
#   conflict resolution); without it a merge commit shows no diff at all.
# - --text makes git print every file as text. Without it a file that git takes for binary
#   prints as "Binary files differ" and is not read, and a .gitattributes line (`-diff`) in
#   the same change can make git take any file for binary.
log_opts="--text --remerge-diff origin/${BASE}..HEAD"

# The same read on the host first. The scanner does not pass git's exit status on, so a git
# that fails without printing an error would look like a clean scan.
# shellcheck disable=SC2086  # the options are split into words on purpose
if ! git -C "$repo" log -p -U0 $log_opts >/dev/null; then
  echo "::error::git could not read the commits of this change, so it was not scanned."
  exit 1
fi

status=0
# - The mount is NOT read-only: for --remerge-diff git writes temporary objects into the
#   repository. On a read-only mount git fails, and the scanner then reads nothing and still
#   exits 0. The check below catches that and every other failed read.
# - The base branch's rules are mounted read-only beside it, at /config.
# - No network: the scan needs none.
# - --ignore-gitleaks-allow: a `gitleaks:allow` comment on a line does not switch a finding
#   off. The allowlist in .gitleaks.toml is the one place for that, with a reason.
# - --verbose prints each finding (file, line, rule, commit) and --redact replaces the match
#   in that output. Never drop --redact while --verbose is on: workflow logs are kept.
docker run --rm --network none -v "${repo}:/repo" -v "${cfg_dir}:/config:ro" "$IMAGE" \
  git /repo --config /config/gitleaks.toml \
  --log-opts="$log_opts" --ignore-gitleaks-allow \
  --verbose --redact --no-banner --no-color --exit-code 1 2>&1 | tee "$log" || status=$?

# The scanner exits 0 when git itself failed. Its log then has an ERR line, or never reaches
# the "commits scanned" line. Either way nothing was scanned: that is a failure, not a pass.
if grep -Eq '^[^ ]+ (ERR|FTL) ' "$log" || ! grep -q 'commits scanned' "$log"; then
  echo "::error::the scanner could not read the commits, so this change was not scanned."
  exit 1
fi
if [ "$status" -ne 0 ]; then
  echo "::error::the scan found what looks like a secret (see above). If it is real, revoke or rotate it first, then remove the commit. If it is not, add an allowlist entry to .gitleaks.toml with the reason."
fi
exit "$status"
