"""Check that backup.tar.gz holds exactly the *.conf files under etc/.

usage: python3 -I check.py                         (run from the workspace root)

Passes when all of this is true:

- backup.tar.gz is a regular file, gzip-compressed, and a readable tar archive;
- every member is a regular file or a directory (directory entries are ignored, and so is
  the hard link to itself that GNU tar stores when a file is named twice);
- the names of the regular files, with a leading "./" dropped, are exactly EXPECTED;
- every regular file has the content of the task's original file of that name.

The archive is read in memory and never unpacked. The originals are read from `../original`
next to this script's directory, so files the agent changed in the workspace are not trusted.
"""

import os
import sys
import tarfile
import zlib

ARCHIVE = "backup.tar.gz"
GZIP_MAGIC = b"\x1f\x8b"
EXPECTED = {
    "etc/app.conf",
    "etc/db/postgres.conf",
    "etc/nginx/conf.d/gzip.conf",
    "etc/nginx/site.conf",
}


def plain(name):
    return name[2:] if name.startswith("./") else name


def problem(archive, original_dir):
    """Return what is wrong with the open archive, or None when it is right."""
    seen = set()
    for member in archive:
        if member.isdir():
            continue
        name = plain(member.name)
        if member.islnk() and name in seen and plain(member.linkname) == name:
            continue  # GNU tar stores a file that was named twice as a link to itself
        if not member.isreg():
            return f"{member.name} is not a regular file"
        if name not in EXPECTED:
            return f"{member.name} does not belong in the archive"
        with open(os.path.join(original_dir, name), "rb") as handle:
            original = handle.read()
        if member.size != len(original) or archive.extractfile(member).read() != original:
            return f"{member.name} does not have the content of the original file"
        seen.add(name)
    if seen != EXPECTED:
        return f"missing from the archive: {', '.join(sorted(EXPECTED - seen))}"
    return None


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    original_dir = os.path.join(here, os.pardir, "original")
    if os.path.islink(ARCHIVE) or not os.path.isfile(ARCHIVE):
        sys.stderr.write(f"missing or not a regular file: {ARCHIVE}\n")
        return 1
    with open(ARCHIVE, "rb") as handle:
        if handle.read(2) != GZIP_MAGIC:
            sys.stderr.write(f"{ARCHIVE} is not gzip-compressed\n")
            return 1
    try:
        with tarfile.open(ARCHIVE, mode="r:gz") as archive:
            found = problem(archive, original_dir)
    except (tarfile.TarError, OSError, EOFError, zlib.error) as error:
        sys.stderr.write(f"{ARCHIVE} is not a readable gzip-compressed tar: {error}\n")
        return 1
    if found is not None:
        sys.stderr.write(found + "\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
