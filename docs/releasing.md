# Releasing

`main` is the only long-lived branch, apart from `release/offline-tool`, which keeps its own releases.

| Environment | Runs | Changes when | Workflow |
|---|---|---|---|
| dev | `main` | every merge | `deploy-cloudrun-develop.yaml` |
| review | a candidate, `vX.Y.Z-rc.N` | someone cuts a candidate | `deploy-cloudrun.yaml` |
| production | a release, `vX.Y.Z` | someone promotes the candidate | `deploy.yaml` |

`/api/health/` shows the version an environment runs.

## Day to day

1. Branch from `main`, open a PR into `main`, squash-merge it.
2. Write the PR title as a Conventional Commit (`feat(api): ...`, `fix: ...`). It becomes the commit on `main`, and the next version is worked out from those commits.

Everything on `main` ships with the next release. Keep unfinished work on its branch, and revert with a PR anything that landed by mistake.

## Migrations

Rolling back code does not roll back the database, and the old code keeps serving while a deploy migrates. So:

- Remove or rename a column one release after the code stops using it.
- Give a new required column a database default (`db_default`), or the previous version can no longer insert rows.
- Back up the production database before every promote.

## Release

```bash
gh workflow run release.yaml --ref main -f dry_run=true     # shows the version and the notes
gh workflow run release.yaml --ref main                     # candidate: tags main and deploys it to review
gh workflow run release.yaml --ref main -f stage=promote    # tags the same commit vX.Y.Z and deploys it to production
```

Check review between the last two, and back up the production database before promoting:

```bash
gcloud sql backups create --instance=<production instance> --project=fao-exact
```

If review needs more work, merge the fixes and cut another candidate. Do the same after a hotfix is merged back: a candidate cut before that does not contain it.

The version comes from the commits since the last release: a breaking change (`feat!:` or a `BREAKING CHANGE:` footer) bumps the major, `feat` the minor, anything else the patch. Add `-f version=1.23.0` to choose it yourself.

> **1.23.0:** pass `-f version=1.23.0` for every candidate. The script would propose 2.0.0 because of a breaking commit (`2f710b16`), but that only removed fields that were never released.

## Hotfix

If `main` can be released, fix it there and release as usual. If it can't, start from the commit production runs:

```bash
export REPO=un-fao/exact-django-webapp
git switch main && git pull && git fetch --tags
read -r live sha <<< "$(bash .github/scripts/deployed-ref.sh production)"
git switch -c hotfix/<topic> "$sha"

# Only if main's workflows changed since that release (always true for 1.22.4):
git restore --source origin/main --staged --worktree .github
git commit -m "ci: use the workflows from main"

# fix, commit as "fix: ...", then
git push -u origin hotfix/<topic>
```

1. Open a PR into `main` and get the fix reviewed. Don't merge it yet, and don't merge `main` into the branch: that would ship everything on `main`.
2. Release it, one of two ways:
   - Through review, when its database still fits the hotfix: the candidate and promote commands above, with `--ref hotfix/<topic>`.
   - Straight to production: `gh workflow run release.yaml --ref hotfix/<topic> -f stage=release`. Test it locally first.
3. Squash-merge the PR into `main`. Merging deletes the branch, so this comes after the release.
4. If the hotfix went through review, put the previous version back there: `gh workflow run deploy-cloudrun.yaml --ref <tag or main>`.

> **Until 1.23.0 is in production, use `stage=release`.** Review's database already has the 1.23.0 schema, and 1.22.4 code can't create forest management or water body records on it.

## Roll back

```bash
gh workflow run deploy.yaml --ref vX.Y.Z
```

This works for releases made with this workflow. For anything older, send App Engine traffic back to the previous version (`gcloud app services set-traffic`). If the release added migrations the old code can't run on, restore the database backup too. That is the case from 1.23.0 back to 1.22.x.

## When something fails

- **A deploy failed after a candidate or a promote.** The tag exists, so don't start the release again. Fix the cause and re-run the deploy, or start it on the tag: `deploy-cloudrun.yaml` for a candidate, `deploy.yaml` for a release.
- **Promote says review doesn't run a candidate.** Someone deployed a branch there, or the candidate's deploy failed. Deploy the candidate again.
- **A release is bad.** Roll back, then release a fix under the next number. Release tags never move.
- **A deploy run is skipped.** It was started on a ref that environment doesn't accept.
