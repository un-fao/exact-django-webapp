#!/usr/bin/env bash
# Tag a release and start its deploy. Run by .github/workflows/release.yaml; see docs/releasing.md.
# Needs REPO, STAGE, VERSION (may be empty), DRY_RUN, GH_TOKEN and a checkout with the full history.
set -euo pipefail

fail() {
  echo "::error::$1"
  exit 1
}

branch="$GITHUB_REF_NAME"
case "$GITHUB_REF" in
  refs/heads/main | refs/heads/hotfix/*) ;;
  *) fail "Releases start from main or a hotfix/* branch, not from $branch." ;;
esac

sha="$GITHUB_SHA"
workflow=deploy.yaml
flags=()
case "$STAGE" in
  candidate)
    version="$(python3 .github/scripts/next_version.py --override "$VERSION")"
    last_rc="$(git tag --list "$version-rc.*" | sed 's/.*-rc\.//' | sort -n | tail -n 1)"
    tag="$version-rc.$((${last_rc:-0} + 1))"
    workflow=deploy-cloudrun.yaml
    flags=(--prerelease)
    ;;
  promote)
    [ -z "$VERSION" ] || fail "promote takes its version from the candidate on review. Leave version empty."
    read -r candidate sha <<< "$(bash .github/scripts/deployed-ref.sh review)" || true
    [[ "$candidate" =~ ^v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+$ ]] \
      || fail "Review runs '$candidate', which is not a release candidate. Cut one first."
    tag="${candidate%-rc.*}"
    if git rev-parse -q --verify "refs/tags/$tag" > /dev/null; then
      fail "$tag already exists. Cut a new candidate."
    fi
    ;;
  release)
    [ "$branch" != main ] || fail "Only a hotfix/* branch can skip review. On main, cut a candidate and promote it."
    tag="$(python3 .github/scripts/next_version.py --override "$VERSION")"
    ;;
  *) fail "Unknown stage '$STAGE'." ;;
esac

# Two hotfixes cut from the same release: shipping the second would undo the first.
if [ "$branch" != main ]; then
  read -r live live_sha <<< "$(bash .github/scripts/deployed-ref.sh production)" || true
  [ -n "$live_sha" ] || fail "Could not find what production runs."
  git merge-base --is-ancestor "$live_sha" "$sha" \
    || fail "Production runs $live (${live_sha:0:7}), which $tag would not contain. Merge that commit into $branch first."
fi

# GITHUB_TOKEN can't tag a commit whose workflows differ from main's: GitHub answers with a bare 403.
if ! git diff --quiet origin/main "$sha" -- .github/workflows; then
  if [ "$branch" = main ]; then
    fail "A workflow change was merged after this commit. Cut a new candidate and promote that."
  fi
  fail "This branch has different workflows from main. Run: git restore --source origin/main --staged --worktree .github && git commit -m 'ci: use the workflows from main'"
fi

previous="$(git describe --tags --abbrev=0 --match 'v[0-9]*' --exclude '*-rc*' "$sha")"
notes="$(mktemp)"
gh api "repos/$REPO/releases/generate-notes" -f tag_name="$tag" -f target_commitish="$sha" \
  -f previous_tag_name="$previous" --jq .body > "$notes"
{
  echo "## $tag at ${sha:0:7} (previous release: $previous)"
  cat "$notes"
} >> "$GITHUB_STEP_SUMMARY"

if [ "$DRY_RUN" = true ]; then
  echo "Dry run: would release $tag at $sha and start $workflow."
  exit 0
fi

gh release create "$tag" --repo "$REPO" --target "$sha" --title "$tag" --notes-file "$notes" "${flags[@]}"
gh workflow run "$workflow" --repo "$REPO" --ref "$tag"
echo "Released $tag at $sha and started $workflow."
