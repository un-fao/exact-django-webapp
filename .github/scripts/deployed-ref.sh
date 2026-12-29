#!/usr/bin/env bash
# Print the ref and commit an environment runs: its newest deployment that succeeded.
# Usage: REPO=un-fao/exact-django-webapp bash .github/scripts/deployed-ref.sh <develop|review|production>
set -euo pipefail

deployments="$(gh api "repos/$REPO/deployments?environment=$1&per_page=30" --jq '.[] | "\(.id) \(.ref) \(.sha)"')"
while read -r id ref sha; do
  [ -n "$id" ] || continue
  state="$(gh api "repos/$REPO/deployments/$id/statuses?per_page=1" --jq '.[0].state // empty')"
  if [ "$state" = success ]; then
    echo "$ref $sha"
    exit 0
  fi
done <<< "$deployments"
