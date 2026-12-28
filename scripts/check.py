"""Repository checks. Run from the checkout root with a full Git history."""

import argparse
import ast
from collections import Counter
import io
import json
from pathlib import Path
import posixpath
import re
import subprocess
import sys
import tempfile
import tokenize
import tomllib
from urllib.parse import unquote
from zipfile import ZipFile


def git(*args):
    return subprocess.check_output(["git", *args])


def tracked():
    return {p.decode() for p in git("ls-files", "-z").split(b"\0") if p}


def headings(path):
    used = set()
    for _, line in markdown(path):
        match = re.match(r"^#{1,6}\s+(.+)$", line)
        if match:
            name = re.sub(r"[^\w -]", "", match[1].strip().lower()).replace(" ", "-")
            suffix = 0
            slug = name
            while slug in used:
                suffix += 1
                slug = f"{name}-{suffix}"
            used.add(slug)
    return used


def markdown(path):
    fence = False
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence:
            yield number, line


def links(files):
    anchors = {}
    for name in sorted(files):
        if not name.endswith(".md"):
            continue
        path = Path(name)
        for line_no, line in markdown(path):
            for match in re.finditer(r"\]\(([^\s)]+)", line):
                target = unquote(match[1].split("#")[0].split("?")[0])
                if re.match(r"[a-zA-Z]+:|//", target):
                    continue
                rel = posixpath.normpath(posixpath.join(posixpath.dirname(name), target)) if target else name
                if rel not in files:
                    if not any(f.startswith(rel + "/") for f in files):
                        yield f"{name}:{line_no}: repair link to {target}"
                    continue
                anchor = unquote(match[1].partition("#")[2])
                if not anchor or not rel.endswith(".md"):
                    continue
                if rel not in anchors:
                    anchors[rel] = headings(Path(rel))
                if anchor not in anchors[rel]:
                    yield f"{name}:{line_no}: missing heading {match[1]}"


def section_rules(files):
    for name in sorted(files):
        if not name.startswith(("src/", "tests/", "adapters/", "hooks/", "scripts/")):
            continue
        path = Path(name)
        if path.suffix == ".py":
            with tokenize.open(path) as source:
                comments = [(t.start[0], t.string) for t in tokenize.generate_tokens(source.readline)
                            if t.type == tokenize.COMMENT]
        elif path.suffix in (".ts", ".tsx"):
            comments = [(n, line) for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
                        if line.lstrip().startswith("//")]
        else:
            continue
        for line, comment in comments:
            if re.search(r" -{18,}\s*$", comment):
                yield f"{name}:{line}: remove the divider and keep only a useful heading"


def test_entry_points(files):
    for name in sorted(files):
        path = Path(name)
        if not path.match("test_*.py") or path.is_symlink():
            continue
        tree = ast.parse(path.read_bytes(), filename=name)
        last_class = max((item.lineno for item in tree.body if isinstance(item, ast.ClassDef)), default=0)
        for node in tree.body:
            if node.lineno >= last_class:
                break
            if not isinstance(node, ast.If):
                continue
            if ast.unparse(node.test) not in ("__name__ == '__main__'", "'__main__' == __name__"):
                continue
            if any(isinstance(call, ast.Call) and ast.unparse(call.func) == "unittest.main"
                   for call in ast.walk(node)):
                yield f"{name}:{node.lineno}: move unittest.main() below the last test class"


def versions(base=None):
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]
    plugin = json.loads(Path(".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    module = ast.parse(Path("src/cli_subagents/__init__.py").read_text(encoding="utf-8"))
    package = [ast.literal_eval(node.value) for node in module.body if isinstance(node, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets)]
    if package != [project["version"]] or plugin["version"] != project["version"]:
        yield "Align the package, pyproject.toml and .claude-plugin/plugin.json versions"

    if base:
        shipped = ("src/", "skills/", "hooks/", "commands/", ".claude-plugin/", "mcp_config.json", "plugin.json")
        changes = git("diff", "--name-only", "-z", base, "--", *shipped)
        old = tomllib.loads(git("show", base + ":pyproject.toml").decode())["project"]["version"]
        if changes and project["version"] == old:
            yield "Bump all three versions when changing shipped files"


def diagnostics(root):
    result = subprocess.run([sys.executable, "-m", "mypy", "--python-version", "3.11",
                             "--ignore-missing-imports", "--no-pretty", "--no-color-output",
                             "--no-incremental", "src/cli_subagents"], cwd=root,
                            stdout=subprocess.PIPE, text=True)
    errors = Counter(re.sub(r":\d+(?::\d+)?: error:", ": error:", line)
                     for line in result.stdout.splitlines() if ": error:" in line)
    if result.returncode not in (0, 1) or bool(result.returncode) != bool(errors):
        raise SystemExit(result.stdout or "mypy did not finish")
    return errors


def compare_types(base):
    with tempfile.TemporaryDirectory() as old:
        with ZipFile(io.BytesIO(git("archive", "--format=zip", base, "src", "pyproject.toml"))) as archive:
            archive.extractall(old)
        before = diagnostics(old)
    after = diagnostics(".")
    print(f"mypy {base[:9]} {before.total()}, current {after.total()}")
    return (after - before).elements()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", metavar="COMMIT", help="Compare types and shipped versions")
    parser.add_argument("--lint", action="store_true")
    args = parser.parse_args()
    files = tracked()
    base = None
    if args.base:
        base = git("rev-parse", "--verify", "--end-of-options", args.base + "^{commit}").decode().strip()
    errors = [*versions(base), *links(files), *section_rules(files), *test_entry_points(files)]
    if base:
        errors.extend(compare_types(base))
    if args.lint:
        cmd = [sys.executable, "-m", "ruff", "check", "--no-cache", "--select",
               "F,E9,C405,C416,C420,PIE810,RET504,SIM114,PERF102", "src", "tests", "adapters", "scripts"]
        if subprocess.run(cmd).returncode:
            errors.append("Fix the lint diagnostics above")
    if errors:
        raise SystemExit("\n".join(errors))
    print("Checked release versions, local Markdown links, section dividers and test entry points.")


if __name__ == "__main__":
    main()
