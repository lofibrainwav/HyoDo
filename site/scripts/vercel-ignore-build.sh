#!/usr/bin/env bash
# Vercel "Ignored Build Step" for hyodo.app. Run from the site/ root directory.
#
# Exit 0 skips the build; any other exit builds. The site reads VERSION and
# ROADMAP.md at build time, so they count as site inputs alongside site/.
#
# Compare against the last successful deployment (VERCEL_GIT_PREVIOUS_SHA),
# not the previous commit: a skipped or failed deployment must not hide a
# change from the next one. When that SHA is missing, not a commit in this
# clone (Vercel clones shallowly), or the diff cannot run, build.
set -u

previous="${VERCEL_GIT_PREVIOUS_SHA:-}"
if [ -z "$previous" ]; then
  echo "No previous successful deployment SHA: building."
  exit 1
fi
if ! git cat-file -e "${previous}^{commit}" 2>/dev/null; then
  echo "Previous deployment ${previous} is not in this clone: building."
  exit 1
fi

git diff --quiet "$previous" HEAD -- . ../VERSION ../ROADMAP.md
status=$?
if [ "$status" -eq 0 ]; then
  echo "No site input changed since ${previous}: skipping."
  exit 0
fi
if [ "$status" -eq 1 ]; then
  echo "Site inputs changed since ${previous}: building."
else
  echo "Could not compare against ${previous} (git diff exit ${status}): building."
fi
exit 1
