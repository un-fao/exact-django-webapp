"""Print the next release version, worked out from the commits since the last vX.Y.Z tag.

See docs/releasing.md for the rules.
"""

import argparse
import re
import subprocess
import sys

VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
BREAKING = re.compile(r"\A\w+(\([^)]*\))?!:|^BREAKING[ -]CHANGE: ", re.MULTILINE)
FEATURE = re.compile(r"feat(\([^)]*\))?:")


def parse(text):
    """Return (major, minor, patch), or None for anything else, candidates included."""
    match = VERSION.fullmatch(text)
    return tuple(int(part) for part in match.groups()) if match else None


def next_version(last, messages, taken, override=None):
    if override is not None:
        if override in taken or override <= last:
            raise ValueError("the requested version already exists or is not newer than the last release")
        return override
    if not messages:
        raise ValueError("nothing has been committed since the last release")

    if any(BREAKING.search(message) for message in messages):
        part = 0
    elif any(FEATURE.match(message) for message in messages):
        part = 1
    else:
        part = 2

    number = last[part] + 1
    while (version := (*last[:part], number, *[0] * (2 - part))) in taken:
        number += 1
    return version


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True, encoding="utf-8").stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--override", default="", help="use this version, for example 1.23.0; empty to work it out")
    args = parser.parse_args()

    override = parse(args.override) if args.override else None
    if args.override and override is None:
        sys.exit(f"'{args.override}' is not a version like 1.23.0")

    last_tag = git("describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", "--exclude", "*-rc*").strip()
    log = git("log", "--no-merges", "--format=%B%x00", f"{last_tag}..HEAD")
    messages = [message.strip() for message in log.split("\0") if message.strip()]
    taken = {parse(tag) for tag in git("tag", "--list", "v*").split()}
    try:
        version = next_version(parse(last_tag), messages, taken, override)
    except ValueError as error:
        sys.exit(f"No version after {last_tag}: {error}")
    print("v" + ".".join(str(part) for part in version))


if __name__ == "__main__":
    main()
