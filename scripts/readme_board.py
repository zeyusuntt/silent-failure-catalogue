#!/usr/bin/env python3
"""Write the agent scoreboards into README.md between the board markers.

Reads the official eval results under results/ (the same files `sfc.py board` reads) and writes a
compact tables, most failures recognized first. Usage: scripts/readme_board.py [catalogue root]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "runner"))
import board_helpers

START, END = "<!-- board:start -->", "<!-- board:end -->"


def rows(root: Path) -> list[dict]:
    out = []
    for path in sorted((root / "results").glob("*/*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("unfrozen") or data.get("recording") != "eval" or not board_helpers.rows(data):
            continue
        out.append(data)
    return out


def table(root: Path) -> str:
    results = rows(root)
    lines = []
    for agent, title in board_helpers.AGENTS:
        selected = sorted((d for d in results if agent in board_helpers.rows(d)),
                          key=lambda d: (-board_helpers.rows(d)[agent]["recognized"],
                                         -board_helpers.rows(d)[agent]["controls_clean"],
                                         d["detector"], d["version"]))
        lines += [f"### {title}", "",
                  "| Detector | Version | Failures recognized | Controls with no false alarm | "
                  "False alarms per healthy hour | Median seconds to recognize |",
                  "|---|---|---|---|---|---|"]
        for d in selected:
            r = board_helpers.rows(d)[agent]
            name = d["detector"] if r.get("complete") else f"{d['detector']} (incomplete)"
            latency = "-" if r.get("median_latency_s") is None else f"{r['median_latency_s']:g}"
            rate = ("-" if r.get("false_positives_per_healthy_hour") is None
                    else f"{r['false_positives_per_healthy_hour']:g}")
            lines.append(f"| {name} | {d['version']} | {r['recognized']}/{r['scenarios']} | "
                         f"{r['controls_clean']}/{r['controls']} | {rate} | {latency} |")
        if agent == "codex-cli" and (note := board_helpers.not_applicable(results)):
            lines += ["", note]
        lines += [""]
    return "\n".join(lines).rstrip()


def main(argv: list[str]) -> int:
    root = Path(argv[0]) if argv else Path(__file__).resolve().parent.parent
    readme = root / "README.md"
    text = readme.read_text(encoding="utf-8")
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) > text.index(END):
        print("README.md needs exactly one board:start and one board:end marker", file=sys.stderr)
        return 2
    head, rest = text.split(START, 1)
    _, tail = rest.split(END, 1)
    readme.write_text(head + START + "\n" + table(root) + "\n" + END + tail, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
