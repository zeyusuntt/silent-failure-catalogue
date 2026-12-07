"""Quick table of every detector on the dev recordings (development aid; the board uses eval).

    python3 runner/devtable.py [detector ...]
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
detectors = sys.argv[1:] or sorted(p.name for p in (ROOT / "adapters" / "detectors").iterdir()
                                   if (p / "detect").exists())
rows = {}
for d in detectors:
    out = subprocess.run([sys.executable, str(ROOT / "runner" / "sfc.py"), "score", "--detector", d,
                          "--recording", "dev", "--stdout"], capture_output=True, text=True)
    if out.returncode != 0:
        rows[d] = {"_error": out.stderr.strip().splitlines()[-1:]}
        continue
    rows[d] = json.loads(out.stdout)["runs"]
sids = sorted({s for r in rows.values() for s in r if not s.startswith("_")})
print("| scenario | " + " | ".join(detectors) + " |")
print("|---|" + "---|" * len(detectors))
for sid in sids:
    cells = []
    for d in detectors:
        run = rows[d].get(sid)
        if not run:
            cells.append("-")
            continue
        v = run["verdict"]
        cell = f"{v} {run['latency_s']}s" if v in ("recognized", "late") else v
        extra = []
        if run.get("false_positives"):
            extra.append("FP " + ",".join(e["state"] for e in run["false_positives"]))
        if run.get("wrong_alarms"):
            extra.append("wrong " + ",".join(e["state"] for e in run["wrong_alarms"]))
        if run.get("errors"):
            extra.append(f"err {run['errors']}")
        cells.append(cell + (" (" + "; ".join(extra) + ")" if extra else ""))
    print(f"| {sid} | " + " | ".join(cells) + " |")
