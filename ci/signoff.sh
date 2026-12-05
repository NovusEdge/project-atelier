#!/usr/bin/env bash
# Fails when a commit in the range has no Signed-off-by line. The forge has no such check of its own.
#   ci/signoff.sh <range>        for example: ci/signoff.sh origin/main..HEAD
set -euo pipefail

range="${1:?usage: ci/signoff.sh <range>}"
left="${range%%..*}"
right="${range##*..}"
if [[ "$range" != *..* || "$range" == *...* || -z "$left" || -z "$right" ]]; then
  echo "usage: ci/signoff.sh <A..B>" >&2
  exit 2
fi
for side in "$left" "$right"; do
  if ! git rev-parse --verify --quiet "$side^{commit}" >/dev/null; then
    echo "unknown revision: $side" >&2
    exit 2
  fi
done

# In a shallow clone, git log stops at the boundary without an error, so commits past it would go unchecked.
if ! git merge-base "$left" "$right" >/dev/null 2>&1; then
  echo "The two ends of $range share no commit in the history that was fetched." >&2
  echo "The pull request has more commits than CI fetches, or its branch point is too far behind the target branch. Rebase onto the target branch, or split the pull request." >&2
  exit 1
fi

# With a separator the trailers print on the commit's own line, so a commit without one is a line of one field.
missing=$(git log --no-merges --format='%h %(trailers:key=Signed-off-by,valueonly,unfold,separator=%x2C)' "$range" | awk 'NF < 2 { print $1 }')

if [ -n "$missing" ]; then
  echo "These commits have no Signed-off-by line. Make each commit with: git commit -s" >&2
  # shellcheck disable=SC2086
  git log --no-walk --format='  %h %s' $missing >&2
  exit 1
fi
echo "$(git rev-list --count --no-merges "$range") commits, all signed off"
