"""The size of each part of the app: unpacked, and compressed on its own as an estimate of its share
of the setup file. python packaging/report_size.py dist/Transcribey"""

import lzma
import sys
from pathlib import Path

root = Path(sys.argv[1])
parts = {}
for path in root.rglob("*"):
    if path.is_file():
        names = path.relative_to(root).parts
        name = names[1] if names[0] == "_internal" and len(names) > 1 else names[0]
        data = path.read_bytes()
        unpacked, packed = parts.get(name, (0, 0))
        parts[name] = (unpacked + len(data), packed + len(lzma.compress(data, preset=6)))
total = [sum(column) for column in zip(*parts.values())]
print(f"{'unpacked MB':>11} {'packed MB':>9}  part")
for name, (unpacked, packed) in [
    *sorted(parts.items(), key=lambda item: -item[1][0])[:16],
    ("everything", total),
]:
    print(f"{unpacked / 2**20:11.1f} {packed / 2**20:9.1f}  {name}")
