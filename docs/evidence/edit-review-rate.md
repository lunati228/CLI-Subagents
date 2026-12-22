# Edits the gate sends to a reviewer

Before 0.2.94, a home agent folder (`~/.claude`, `~/.codex`, `~/.gemini`) with more than 256 files sent every edit of an
Antigravity or OpenCode job to a reviewer, because the hard-link check couldn't finish. Now that only happens when the edited file has
a second name.

Input: an edit of each of the 482 tracked files in this repo, judged against the PC's real home folder (30,115, 37,730 and 41,319
files in those three folders). Both runs at the same time, 2026-12-22, Windows 11, Python 3.12.

| | approved | reviewed: folder too large | reviewed: other reason | median per edit | slowest |
|---|---:|---:|---:|---:|---:|
| before (`ee5a871`) | 0 | 478 | 4 | 28 ms | 64 ms |
| after | 478 | 0 | 4 | 148 ms | 352 ms |

The four others are a CI workflow and three files with agent instructions or settings. The check takes longer because it no longer
stops at the first large folder.

Script: `docs/evidence/edit-review-rate.py`, SHA-256 `55006c07fd9b66141745b99df0bf6fd80ab831bbf60f095bb78eda7d32013352`. For the older version, pass the
`src` folder of `git archive ee5a871 src`.

Raw output, before:

```text
  478 review   a home agent folder was too large to check fully
    1 review   it edits a CI workflow
    3 review   it edits agent instructions or settings
482 files, median 28 ms, slowest 64 ms per edit
```

After:

```text
  478 approve  
    1 review   it edits a CI workflow
    3 review   it edits agent instructions or settings
482 files, median 148 ms, slowest 352 ms per edit
```

What stays strict: a file with a second hard link, a file system that doesn't report the number of links, a home agent folder that
leads to the edited file's own folder, and a workspace agent folder with more than 1024 files. Not caught any more: a symlink
beyond the first 256 files of a home agent folder that points at the edited file.
