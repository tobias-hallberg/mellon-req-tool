"""PDF export timing, split out because it is slow. Usage: bench_export.py REPO"""

import sys
import time
from pathlib import Path

from mellon import export, load_document

ROOT = Path(sys.argv[1]).resolve()
doc = load_document(ROOT / "SRS")
parents = {"SYS": load_document(ROOT / "SYS")}
start = time.perf_counter()
content = export.build_content(doc, parents=parents)
print(f"build_content {time.perf_counter() - start:.2f}s", flush=True)
for run in ("first", "second"):  # the first one also reads the fonts
    start = time.perf_counter()
    pdf = export.typeset(content)
    print(f"typeset, {run} {time.perf_counter() - start:.2f}s, {len(pdf):,d} bytes", flush=True)
