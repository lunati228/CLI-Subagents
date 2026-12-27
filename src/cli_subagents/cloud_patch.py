"""Check a Git patch against an isolated index. Never write into the checkout."""

import base64
import gzip
import hashlib
import io
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zlib

from .fsutil import find_program

CHUNK = 6144


def check(ok, message):
    if not ok:
        raise ValueError(message)


def safe_path(name):
    parts = name.split("/")
    return (len(name) <= 220 and all(
        re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9 _.-]*", p) and p[-1] not in " ."
        and not re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", p)
        and p.lower() not in ("agents.md", "claude.md", "claude.local.md", "node_modules")
        for p in parts))


def git(cwd, *args, data=None, objects=None):
    binary = find_program("git")
    check(binary, "Git is required")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    if objects:
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(objects)
    result = subprocess.run([binary, "-c", "core.autocrlf=false", *args], cwd=cwd,
                            env=env, input=data or b"", capture_output=True, timeout=60)
    check(result.returncode == 0, f"Local Git {args[0]} failed. Check the base and patch.")
    return result.stdout


def origins(repo):
    for prefix in ("https://github.com/", "git@github.com:", "ssh://git@github.com/"):
        for suffix in ("", ".git"):
            yield prefix + repo.lower() + suffix


def repo_base(cwd, repo):
    check(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repo),
          "Specify the GitHub owner/repository")
    check(git(cwd, "rev-parse", "--show-prefix").strip() == b"", "Use the checkout root")
    url = git(cwd, "remote", "get-url", "origin").decode().strip()
    check(url.lower() in origins(repo), "Origin does not match approved repository")
    base = git(cwd, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    check(re.fullmatch("[0-9a-f]{40}", base), "Only SHA-1 Git repositories supported")
    refs = git(cwd, "for-each-ref", "--contains", base, "--format=%(refname)", "refs/remotes/origin/")
    check(refs.strip(), "Base needs an existing origin tracking ref. Never push for this operation.")
    return base


def decode(outputs, base, *, patch_file=None):
    """CSA2 gzip chunks, or the original file retrieved separately by the manager."""
    headers = [s for s in outputs if s.startswith(("CSA1 ", "CSA2 "))]
    check(len(headers) == 1, "Missing or duplicate patch manifest")
    fields = headers[0].split()
    legacy = fields[0] == "CSA1"
    check(len(fields) == (5 if legacy else 6) and fields[1] == base and re.fullmatch("[0-9a-f]{40}", fields[2])
          and re.fullmatch("[0-9]+", fields[3]) and re.fullmatch("[0-9a-f]{64}", fields[4]),
          "Invalid manifest or wrong base")
    size = int(fields[3])
    wire_size = size if legacy else int(fields[5])
    check(size > 0 and wire_size > 0, "Empty patch")
    if patch_file is not None:
        check(patch_file.is_file() and patch_file.stat().st_size == size, "Wrong patch file size")
        patch = patch_file.read_bytes()
    else:
        chunk = 4096 if legacy else CHUNK
        chunks = [s for s in outputs if s.startswith(("CSA1-", "CSA2-"))]
        check(len(chunks) == (wire_size + chunk - 1) // chunk, "Missing or duplicate patch chunks")
        wire = io.BytesIO()
        for i, s in enumerate(chunks):
            tag, _, payload = s.partition(" ")
            check(tag == f"{fields[0]}-{i}" and len(payload) <= 4 * ((chunk + 2) // 3), "Invalid chunk order or size")
            part = base64.b64decode(payload, validate=True)
            check(len(part) == min(chunk, wire_size - wire.tell()), "Truncated chunk")
            wire.write(part)
        wire.seek(0)
        if legacy:
            patch = wire.read()
        else:
            try:
                with gzip.GzipFile(fileobj=wire) as stream:
                    patch = stream.read(size + 1)
            except (OSError, EOFError, OverflowError, zlib.error) as error:
                raise ValueError("Invalid gzip patch") from error
    check(len(patch) == size and hashlib.sha256(patch).hexdigest() == fields[4], "Patch digest mismatch")
    return patch, fields[2]


def verify(cwd, base, paths, patch, tree, scratch):
    """Apply into disposable Git objects and index. No checkout, filters or hooks from the project."""
    check(patch.startswith(b"diff --git "), "Invalid patch")
    for size in re.findall(rb"^(?:literal|delta) ([0-9]+)", patch, re.M):
        check(int(size) <= max(1024 * 1024, len(patch) * 1024), "Implausible binary change size")
    objects = Path(git(cwd, "rev-parse", "--path-format=absolute", "--git-path", "objects").decode().strip())
    check(objects.is_dir() and os.pathsep not in str(objects), "Missing local object store")
    with tempfile.TemporaryDirectory(dir=scratch) as dest:
        git(dest, "init", "--quiet", "--bare", "--object-format=sha1")
        def run(*args, data=None):
            return git(dest, *args, data=data, objects=objects)

        run("read-tree", base)
        run("apply", "--cached", "--binary", "--whitespace=nowarn", "-", data=patch)
        check(run("write-tree").decode().strip() == tree, "Returned tree mismatch")
        entries = run("diff-index", "--cached", "--no-renames", "--raw", "-z", base, "--").split(b"\0")
        check(len(entries) >= 3 and len(entries) % 2, "No changes")
        changed = []
        for meta, raw in zip(entries[::2], entries[1::2]):
            name = raw.decode("utf-8")
            check(safe_path(name) and name in paths, "Patch outside approved file list")
            old, new = meta.lstrip(b":").split()[:2]
            check({old, new} <= {b"100644", b"100755", b"000000"} and
                  (old == new or new == b"000000" or old == b"000000" and new == b"100644"),
                  "Unsupported mode, symlink or submodule")
            changed.append(name)
        check(len({x.casefold() for x in changed}) == len(changed), "Conflicting Windows filenames")
        # Export only the changes Git actually parsed, never trailing or ignored input.
        clean = run("diff", "--cached", "--no-renames", "--binary", "--full-index",
                    "--no-ext-diff", "--no-textconv", base, "--")
        run("read-tree", base)
        run("apply", "--cached", "--binary", "--whitespace=nowarn", "-", data=clean)
        check(run("write-tree").decode().strip() == tree, "Local patch did not replay")
        return clean, changed
