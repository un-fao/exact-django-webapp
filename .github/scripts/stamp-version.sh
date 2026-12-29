#!/usr/bin/env bash
# Write the version being deployed into the package. Finalized projects store it
# (api/services/finalization.py, 32 characters at most) and /api/health/ shows it.
set -euo pipefail

if [[ "$GITHUB_REF_TYPE" == tag && "$GITHUB_REF_NAME" =~ ^v([0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?)$ ]]; then
  version="${BASH_REMATCH[1]}"
else
  version="dev+${GITHUB_SHA:0:7}"
fi

file=djangoexact/djangoexact/__init__.py
sed -i "s|^__version__ = .*|__version__ = \"$version\"|" "$file"
grep -qF "__version__ = \"$version\"" "$file"
echo "Version: $version" | tee -a "$GITHUB_STEP_SUMMARY"
