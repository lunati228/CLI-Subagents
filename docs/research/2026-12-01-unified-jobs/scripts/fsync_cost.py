"""Time csa's atomic job-record write with and without fsync before the rename.

Usage: python fsync_cost.py [count]   (run from the repository root with PYTHONPATH=src)

Writes a status.json-sized record `count` times in a temporary folder, once the
way fsutil.write_private wrote before 0.2.58 (no flush/fsync) and once with
flush + os.fsync before os.replace, and prints the median and p95 per write.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time


def write(path: Path, data: bytes, durable: bool) -> None:
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        if durable:
            handle.flush()
            os.fsync(handle.fileno())
    os.replace(temporary, path)


def main() -> None:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    record = {"job_id": "20261201-120000-abcdef", "state": "running", "progress": {"tool_uses": 42, "last_text": "x" * 400},
              "attempts": [{"account": "primary", "started_at": time.time(), "session_id": "s" * 36}] * 3}
    data = (json.dumps(record, indent=2) + "\n").encode("utf-8")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "status.json"
        for durable in (False, True):
            samples = []
            for _ in range(count):
                start = time.perf_counter()
                write(path, data, durable)
                samples.append((time.perf_counter() - start) * 1000)
            samples.sort()
            print(f"fsync={durable}: {count} writes of {len(data)} bytes, median {statistics.median(samples):.3f} ms, "
                  f"p95 {samples[int(len(samples) * 0.95) - 1]:.3f} ms, total {sum(samples):.1f} ms")


if __name__ == "__main__":
    main()
