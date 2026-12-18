#!/usr/bin/env bash
#
# Pre-commit hook step (lefthook.yml).
# ADVISORY only (never blocks): the offline archive viewer's build output is COMMITTED at
# app/export/viewer_assets/, and it bundles web/src + shared/src BY SOURCE — so editing any of
# its inputs without refreshing the dist is what makes CI's rebuild-and-diff gate fail. We only
# nudge: rebuilding here would need node_modules + ~40s, and plenty of edits (a test, a comment)
# genuinely don't move the output.
set -euo pipefail

STAGED_ALL="$(git diff --cached --name-only --diff-filter=ACMR || true)"
if grep -qE '^(viewer/src/|viewer/package|shared/src/|web/src/lib/)' <<<"$STAGED_ALL" \
   && ! grep -q '^app/export/viewer_assets/' <<<"$STAGED_ALL"; then
  echo "pre-commit: you changed offline-viewer inputs (viewer/src, viewer/package*, shared/src" >&2
  echo "            or web/src/lib) without refreshing the committed dist. CI's dist-diff gate" >&2
  echo "            will fail if the output changed — run 'npm run build:viewer' and, if" >&2
  echo "            app/export/viewer_assets/ moves, commit it too. (Advisory only.)" >&2
fi
