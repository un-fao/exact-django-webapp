# Agent Instructions

## Quick Reference

## Important Rules

- Before doing any work, always endure that you're in the right branch relative to the work you're about to perform
- `main` is the only long-lived branch, apart from `release/offline-tool`. Branch from `origin/main` and open PRs against `main`, with a Conventional Commit title
- Production hotfixes start from the commit production runs, not from `main`. See `docs/releasing.md`
- Never start the Release workflow or a deploy unless the user asks for that release

## Non-Interactive Shell Commands

**ALWAYS use non-interactive flags** with file operations to avoid hanging on confirmation prompts.

Shell commands like `cp`, `mv`, and `rm` may be aliased to include `-i` (interactive) mode on some systems, causing the agent to hang indefinitely waiting for y/n input.

**Use these forms instead:**
```bash
# Force overwrite without prompting
cp -f source dest           # NOT: cp source dest
mv -f source dest           # NOT: mv source dest
rm -f file                  # NOT: rm file

# For recursive operations
rm -rf directory            # NOT: rm -r directory
cp -rf source dest          # NOT: cp -r source dest
```

**Other commands that may prompt:**
- `scp` - use `-o BatchMode=yes` for non-interactive
- `ssh` - use `-o BatchMode=yes` to fail instead of prompting
- `apt-get` - use `-y` flag
- `brew` - use `HOMEBREW_NO_AUTO_UPDATE=1` env var