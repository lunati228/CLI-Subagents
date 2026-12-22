"""Properties of the managed blocks csa keeps in the user's own instruction files (`csa rules`, `csa context`).

Rule: only the bytes from one marker to the other are csa's. Every other byte stays, whatever the file holds
and however often the block is installed, replaced and removed, also when a write is cut short.
"""

import os
from pathlib import Path
import stat
import unittest
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from test_props_config_files import Crash, CrashAt
from cli_subagents import context, rules

KINDS = (((rules.START, rules.END), "delegation rules", ".csa-rules-backup"),
         ((context.START, context.END), context.LABEL, context.BACKUP))


class ManagedBlockProperties(TempHome):
    """34df63e (symlinks), 17640a3 (hard links), 2c0116f CLI-13 (file modes), 4f00aba and d946ef1 (two blocks)."""

    def draw(self, g):
        """Bytes of the user's: any newline style, sometimes a BOM or bytes that aren't UTF-8."""

        data = g.text().encode("utf-8") + g.choice((b"", b"\xff\xc3(", b"\n", b"\r\n", b"\r", b"\n\n"))
        return (b"\xef\xbb\xbf" if g.boolean(0.2) else b"") + data

    def file(self, g, data):
        """The instruction file, sometimes with a second name: (path csa is given, other names)."""

        folder = self.root / f"files{len(list(self.root.glob('files*')))}"
        folder.mkdir()
        path = folder / "AGENTS.md"
        path.write_bytes(data)
        if os.name != "nt":
            path.chmod(g.choice((0o600, 0o640, 0o644, 0o664)))
        way = g.choice(("plain", "hard link", "symlink"))
        other = folder / "other.md"
        if way == "hard link":
            os.link(path, other)
        elif way == "symlink":
            try:
                other.symlink_to(path)
                return other, [path], way
            except OSError:
                return path, [], "plain"  # Windows without the right to create symlinks
        return path, [other] if way == "hard link" else [], way

    def update(self, path, kind, body):
        markers, label, suffix = kind
        block = None if body is None else f"{markers[0]}\n{body}\n{markers[1]}"
        return rules.update_file(path, block, markers=markers, label=label, backup_suffix=suffix)

    @prop(cases=60)
    def test_only_the_bytes_between_the_markers_ever_change(self, g):
        original = self.draw(g)
        path, others, way = self.file(g, original)
        mode = stat.S_IMODE(path.stat().st_mode)
        kind, neighbour = g.shuffled(KINDS)
        self.update(path, kind, g.text())
        installed = path.read_bytes()
        self.assertTrue(installed.startswith(original), installed)
        self.assertEqual(installed[len(original):].lstrip(b"\r\n")[:len(kind[0][0])], kind[0][0].encode())
        if original:  # a blank line stands between the user's text and the block
            before = installed[:installed.index(kind[0][0].encode())]
            self.assertTrue(before.replace(b"\r\n", b"\n").replace(b"\r", b"\n").endswith(b"\n\n"), before)
        # The user writes around the block, and the other command keeps its own block in the same file.
        head, tail = original + self.draw(g) + b"\n", b"\n" + self.draw(g)
        if g.boolean():
            tail += f"\n{neighbour[0][0]}\nother block\n{neighbour[0][1]}\n".encode()
        with path.open("r+b") as handle:
            handle.write(head + installed[installed.index(kind[0][0].encode()):] + tail)
        for _ in range(g.integer(1, 3)):
            body = g.text("\r")  # csa renders its blocks with "\n"
            self.update(path, kind, body)
            now = path.read_bytes()
            self.assertTrue(now.startswith(head + kind[0][0].encode()) and now.endswith(kind[0][1].encode() + tail), now)
            middle = now[len(head):len(now) - len(tail)].decode("utf-8")
            self.assertEqual(middle.replace("\r\n", "\n").replace("\r", "\n"), f"{kind[0][0]}\n{body}\n{kind[0][1]}")
        self.update(path, kind, None)
        self.assertEqual(path.read_bytes(), head + tail)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
        for other in others:
            self.assertEqual(other.read_bytes(), head + tail)
            self.assertTrue(os.path.samefile(other, path))
        self.assertEqual(path.is_symlink(), way == "symlink")

    @prop(cases=25)
    def test_installing_and_removing_again_and_again_adds_nothing(self, g):
        path, _, _ = self.file(g, self.draw(g))
        kind = g.choice(KINDS)
        sizes = []
        for _ in range(3):
            self.update(path, kind, g.word())
            self.update(path, kind, None)
            sizes.append(path.read_bytes())
        self.assertEqual(sizes[0], sizes[2])

    @prop(cases=30)
    def test_damaged_markers_are_never_guessed_at(self, g):
        kind = g.choice(KINDS)
        start, end = (marker.encode() for marker in kind[0])
        pieces = g.choice(((start,), (end,), (end, start), (start, start, end), (start, end, end), (start, end, start, end)))
        data = b"".join(self.draw(g) + piece for piece in pieces) + self.draw(g)
        path, _, _ = self.file(g, data)
        with self.assertRaises(ValueError):
            self.update(path, kind, g.choice((None, "new")))
        self.assertEqual(path.read_bytes(), data)

    @prop(cases=30)
    def test_a_cut_off_write_leaves_the_users_bytes_on_disk(self, g):
        data = self.draw(g) + b"rules of my own"
        path, _, way = self.file(g, data)

        def cut_off(handle, new):
            handle.seek(0)
            handle.truncate()
            handle.write(new[:g.integer(0, len(new))])
            raise Crash

        in_place = cut_off if way == "hard link" and g.boolean() else rules._write_in_place
        with CrashAt(g.integer(0, 6)), patch.object(rules, "_write_in_place", in_place):
            self.update(path, KINDS[0], g.text())
        copies = [item.read_bytes() for item in Path(os.path.realpath(path)).parent.iterdir()]
        if way != "hard link":  # that one is written in place, behind a backup
            copies = [path.read_bytes()]
        self.assertTrue(any(copy.startswith(data) for copy in copies), copies)


if __name__ == "__main__":
    unittest.main()
