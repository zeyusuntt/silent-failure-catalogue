#!/usr/bin/env python3
"""The catalogue's runner: list scenarios, replay fixtures through a detector, score, write results.

    python3 runner/sfc.py list
    python3 runner/sfc.py score --detector reference-poller [--scenario S01 ...]
    python3 runner/sfc.py board

Standard library only, Python 3.11 or later. SPEC.md is the contract this file implements.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fixture as fixture_mod  # noqa: E402
import scoring  # noqa: E402
import ci_checks  # noqa: E402
import board_helpers  # noqa: E402

ROOT = HERE.parent
CATALOGUE_VERSION = "0.2.0"
CALL_TIMEOUT_S = 20
MAX_OUTPUT_BYTES = 1 << 20
SYSTEM_PATH = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"


# --- scenarios and fixtures ------------------------------------------------------------------


def load_scenarios(root: Path) -> dict[str, dict]:
    out = {}
    for path in sorted((root / "scenarios").glob("*/scenario.json")):
        scenario = json.loads(path.read_text(encoding="utf-8"))
        scenario.setdefault("agent", "claude-code")
        scenario["_dir"] = path.parent
        out[scenario["id"]] = scenario
    return out


def fixture_dirs(scenario: dict, recording: str) -> list[Path]:
    """Version 0.2 permits at most one fixture per scenario and recording."""
    base = scenario["_dir"] / "fixtures"
    paths = sorted(p for p in base.glob(f"*/{recording}") if (p / "frames.jsonl").exists())
    if len(paths) > 1:
        versions = ", ".join(p.parent.name for p in paths)
        raise scoring.InvalidFixture(
            f"{scenario['id']} {recording}: more than one fixture in version 0.2 ({versions})")
    return paths


# --- replay ----------------------------------------------------------------------------------


def _materialize(world: Path, fx: fixture_mod.Fixture, frame: fixture_mod.Frame,
                 previous: dict[str, dict]) -> None:
    for rel in set(previous) - set(frame.files):
        target = world / rel
        if target.is_file() or target.is_symlink():
            target.unlink()
    for rel, info in frame.files.items():
        target = world / rel
        if previous.get(rel, {}).get("blob") != info["blob"] or not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(fx.blob(info["blob"]))
        os.utime(target, (info["mtime"], info["mtime"]))


def _shim_data(shim_dir: Path, fx: fixture_mod.Fixture, frame: fixture_mod.Frame) -> None:
    table = {cmd: {"stdout": fx.blob(c["blob"]).decode("utf-8", "replace"), "exit": c.get("exit", 0)}
             for cmd, c in frame.commands.items()}
    (shim_dir / "commands.json").write_text(json.dumps(table), encoding="utf-8")
    (shim_dir / "procs.json").write_text(json.dumps({"alive": frame.procs}), encoding="utf-8")


def _env(world: Path, state: Path, shim_dir: Path, tmp: Path, now: float) -> dict[str, str]:
    return {
        "HOME": str(world),
        "CLAUDE_CONFIG_DIR": str(world / ".claude"),
        "PATH": f"{HERE / 'shim'}:{SYSTEM_PATH}",
        "PYTHONPATH": str(HERE / "clockshim"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TMPDIR": str(tmp),
        "TZ": "UTC",
        "LC_ALL": "C",
        "LANG": "C",
        "SFC_MODE": "replay",
        "SFC_NOW": repr(now),
        "SFC_STATE": str(state),
        "SFC_SHIM_DATA": str(shim_dir),
        "SFC_PROCS": str(shim_dir / "procs.json"),
    }


def _parse(stdout: bytes, world: Path, state: Path) -> tuple[list[dict], int]:
    """Valid event lines, and how many lines were invalid. Paths of the run's own folders are
    replaced by placeholders so results do not depend on where the runner ran."""
    events, invalid = [], 0
    data = stdout[:MAX_OUTPUT_BYTES]
    if len(stdout) > MAX_OUTPUT_BYTES:
        data = data.rpartition(b"\n")[0]  # only complete lines within the limit
    text = data.decode("utf-8", "replace")
    paths = ((world, "<world>"), (state, "<state>"),
             (world.parent / "shim", "<shim>"), (world.parent / "tmp", "<scratch>"),
             (world.parent, "<run>"))
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            invalid += 1
            continue
        if (not isinstance(obj, dict) or not isinstance(obj.get("state"), str)
                or obj["state"] not in scoring.STATES
                or not isinstance(obj.get("worker"), str)):
            invalid += 1
            continue
        event = {"worker": obj["worker"], "state": obj["state"]}
        for key in ("text", "next"):
            if isinstance(obj.get(key), str) and obj[key]:
                value = obj[key]
                for path, placeholder in paths:
                    value = value.replace(str(path), placeholder)
                event[key] = value
        events.append(event)
    return events, invalid


def _git_common_dir(root: Path) -> Path | None:
    """Resolve a worktree's git metadata without invoking git."""
    marker = root / ".git"
    if not marker.is_file():
        return None
    text = marker.read_text(encoding="utf-8").strip()
    if not text.startswith("gitdir: "):
        raise ValueError(f"invalid git metadata: {marker}")
    gitdir = (marker.parent / text[len("gitdir: "):]).resolve()
    commondir = gitdir / "commondir"
    if commondir.is_file():
        return (gitdir / commondir.read_text(encoding="utf-8").strip()).resolve()
    return gitdir


def _isolated(argv: list[str], detector_dir: Path, tmp: Path,
              root: Path | None = None) -> list[str]:
    """Hide catalogue roots and main checkouts, then restore only replay inputs.

    The host root remains read-only for runtime dependencies; this masks catalogue data,
    rather than constructing an empty filesystem.
    """
    roots = {ROOT.resolve(), HERE.parent.resolve(), (root or ROOT).resolve()}
    hidden = set(roots)
    for catalogue in roots:
        common = _git_common_dir(catalogue)
        if common is not None:
            hidden.add(common)
            if not common.is_relative_to(catalogue):
                hidden.add(common.parent)  # main checkout, including sibling worktrees
    # Parent mounts already hide their descendants. Apply all masks before restoring inputs.
    hidden = {p for p in hidden if not any(p != q and p.is_relative_to(q) for q in hidden)}
    cmd = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-net",
           "--die-with-parent"]
    for path in sorted(hidden):
        cmd += ["--tmpfs", str(path)]
    cmd += ["--ro-bind", str(HERE / "shim"), str(HERE / "shim"),
            "--ro-bind", str(HERE / "clockshim"), str(HERE / "clockshim"),
            "--ro-bind", str(detector_dir), str(detector_dir), "--bind", str(tmp), str(tmp)]
    return cmd + argv


ISOLATE = False


def _call(argv: list[str], env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    """Capture at most the stdout limit plus one overflow byte, within the call timeout."""
    deadline = time.monotonic() + CALL_TIMEOUT_S
    with subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        output = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise subprocess.TimeoutExpired(argv, CALL_TIMEOUT_S)
                    chunk = os.read(proc.stdout.fileno(),
                                    min(65536, MAX_OUTPUT_BYTES + 1 - len(output)))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > MAX_OUTPUT_BYTES:
                        proc.kill()
                        break
            proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        return subprocess.CompletedProcess(argv, proc.returncode, bytes(output))


def replay(detector_dir: Path, fx: fixture_mod.Fixture, root: Path | None = None) -> dict:
    """Run the detector at every frame. Returns events stamped with frame times, and error counts."""
    detect = detector_dir / "detect"
    with tempfile.TemporaryDirectory(prefix="sfc-") as tmp_name:
        tmp = Path(tmp_name).resolve()
        world, state, shim_dir, scratch = (tmp / "world", tmp / "state", tmp / "shim", tmp / "tmp")
        for d in (world, state, shim_dir, scratch):
            d.mkdir()
        events: list[dict] = []
        errors: list[dict] = []
        previous: dict[str, dict] = {}
        last_t = None
        for index, frame in enumerate(fx.frames):
            _materialize(world, fx, frame, previous)
            previous = frame.files
            _shim_data(shim_dir, fx, frame)
            argv = [str(detect), "--world", str(world), "--now", repr(frame.t),
                    "--state", str(state)]
            if ISOLATE:
                argv = _isolated(argv, detector_dir.resolve(), tmp, root=root)
            try:
                proc = _call(argv, _env(world, state, shim_dir, scratch, frame.t), scratch)
            except subprocess.TimeoutExpired:
                errors.append({"frame": index, "error": "timeout"})
                last_t = frame.t
                continue
            except OSError as exc:
                errors.append({"frame": index, "error": f"cannot run: {exc.strerror}"})
                last_t = frame.t
                continue
            found, invalid = _parse(proc.stdout, world, state)
            if len(proc.stdout) > MAX_OUTPUT_BYTES:
                errors.append({"frame": index, "error": "output over 1 MB"})
            elif proc.returncode != 0:
                errors.append({"frame": index, "error": f"exit {proc.returncode}"})
            if invalid:
                errors.append({"frame": index, "error": f"{invalid} invalid line(s)"})
            gap = None if last_t is None else round(frame.t - last_t, 3)
            for event in found:
                event["t"] = frame.t
                event["gap"] = gap
                events.append(event)
            last_t = frame.t
    return {"events": events, "errors": errors}


def _compact(events: list[dict]) -> list[dict]:
    """One entry per distinct event (worker, state, text, next), with the first and last frame
    time it was reported at and how many frames reported it."""
    out: dict[tuple, dict] = {}
    for e in events:
        key = (e["worker"], e["state"], e.get("text"), e.get("next"))
        if key in out:
            out[key]["last_t"] = e["t"]
            out[key]["frames"] += 1
            continue
        entry = {k: e[k] for k in ("t", "worker", "state", "text", "next") if k in e}
        entry.update(last_t=e["t"], frames=1)
        out[key] = entry
    return list(out.values())


def score_detector(root: Path, detector: str, only: list[str] | None, recording: str) -> dict:
    detector_dir = root / "adapters" / "detectors" / detector
    meta = json.loads((detector_dir / "adapter.json").read_text(encoding="utf-8"))
    agents = list(dict.fromkeys(meta.get("agents", ["claude-code"])))
    scenarios = load_scenarios(root)
    runs: dict[str, dict] = {}
    for sid, scenario in scenarios.items():
        track = scenario.get("track", "ranked")
        agent = scenario.get("agent", "claude-code")
        if agent not in agents:
            runs[sid] = {"verdict": "not_applicable", "track": track, "agent": agent}
            continue
        selected = not only or sid in only
        if not selected and track != "ranked":
            continue
        folders = fixture_dirs(scenario, recording) if selected else []
        if not folders:
            runs[sid] = {"verdict": "missing", "track": track, "errors": 0,
                         "false_positives": [], "wrong_alarms": [], "healthy_s": 0,
                         "events": [], "error_log": []}
        else:
            fdir = folders[0]
            fx = fixture_mod.load(fdir)
            replayed = replay(detector_dir, fx, root=root)
            span = (fx.frames[0].t, fx.frames[-1].t)
            result = scoring.score_run(scenario, fx.truth, fx.roles, replayed["events"], span,
                                       errors=len(replayed["errors"]))
            result["fixture"] = str(fdir.relative_to(root))
            result["track"] = track
            result["events"] = _compact(replayed["events"])
            result["error_log"] = replayed["errors"]
            runs[sid] = result
        runs[sid]["agent"] = agent
    rows = {}
    for agent in agents:
        public = {sid: s for sid, s in scenarios.items()
                  if s.get("agent", "claude-code") == agent and s.get("track", "ranked") == "ranked"}
        ranked = {sid: r for sid, r in runs.items() if sid in public}
        rows[agent] = scoring.row(ranked, public)
    return {
        "catalogue": CATALOGUE_VERSION,
        "detector": meta.get("name", detector),
        "version": meta.get("version", "unknown"),
        "recording": recording,
        "agents": agents,
        "rows": rows,
        "row": rows.get("claude-code", rows.get("codex-cli")),
        "runs": runs,
    }


# --- scoreboard ------------------------------------------------------------------------------


def _fmt(x: object) -> str:
    if x is None:
        return "-"
    if isinstance(x, float):
        return f"{x:g}"
    return str(x)


def board(root: Path) -> str:
    results = []
    for path in sorted((root / "results").glob("*/*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("unfrozen"):
            raise ValueError(f"unfrozen result cannot enter scoreboard: {path}")
        if data.get("recording") == "eval" and board_helpers.rows(data):
            results.append(data)
    lines = [
        "# Scoreboard", "",
        f"Catalogue {CATALOGUE_VERSION}. Recognition on recorded coding-agent sessions:",
        "the detector is asked at every recorded frame what is wrong. This measures whether and how",
        "soon it recognizes a failure, not whether or when an alert reaches anyone (SPEC.md section 1).",
        "Generated by `python3 runner/sfc.py board`; do not edit.",
    ]
    for agent, title in board_helpers.AGENTS:
        selected = [d for d in results if agent in board_helpers.rows(d)]
        lines += ["", f"## {title}", "",
                  "| Detector | Version | Recognized | Median latency (s) | Late | Wrong alarms | "
                  "False positives (per healthy hour) | Healthy hours | Controls clean | Next step | Missing | Errors |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for d in selected:
            r = board_helpers.rows(d)[agent]
            name = d["detector"] if r.get("complete") else f"{d['detector']} (incomplete: not ranked)"
            lines.append(
                f"| {name} | {d['version']} | {r['recognized']}/{r['scenarios']} | "
                f"{_fmt(r['median_latency_s'])} | {r['late']} | {r['wrong_alarms']} | "
                f"{r['false_positives']} ({_fmt(r['false_positives_per_healthy_hour'])}) | "
                f"{_fmt(r['healthy_hours'])} | {r['controls_clean']}/{r['controls']} | "
                f"{_fmt(r['next_step_share'])} | {r.get('missing', 0)} | {r['errors']} |")
        if agent == "codex-cli" and (note := board_helpers.not_applicable(results)):
            lines += ["", note]
        lines += ["", "### Per scenario", ""] + board_helpers.scenario_table(selected, agent)
    return "\n".join(lines) + "\n"


# --- recording (maintainers) -----------------------------------------------------------------


def record(root: Path, sid: str, recording: str, attempts: int) -> int:
    import time as _time

    import live
    import recipes
    import redact

    scenarios = load_scenarios(root)
    scenario = scenarios[sid]
    if scenario.get("agent") == "codex-cli":
        import live_codex
        import recipes_codex

        try:
            query = subprocess.run(["codex", "--version"], stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=60)
            words = query.stdout.split()
            if query.returncode != 0 or not words:
                raise ValueError("Codex version query failed")
            preflight_version = _codex_version(words[-1])
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            print(f"not recording: Codex version: {exc}", file=sys.stderr)
            return 3
        dest = scenario["_dir"] / "fixtures" / f"codex-{preflight_version}" / recording
        if dest.exists():
            print(f"not recording: {dest.relative_to(root)} exists", file=sys.stderr)
            return 3
        log_path = root / "docs" / "recordings.md"
        for attempt in range(1, attempts + 1):
            stamp = _time.strftime("%Y%m%dT%H%M%S")
            raw = root / "out" / "raw" / f"{sid}-{recording}-{stamp}"
            collision_deadline = _time.monotonic() + 2
            while raw.exists() and _time.monotonic() < collision_deadline:
                _time.sleep(0.05)
                stamp = _time.strftime("%Y%m%dT%H%M%S")
                raw = root / "out" / "raw" / f"{sid}-{recording}-{stamp}"
            if raw.exists():
                print(f"not recording: raw path already exists: {raw}", file=sys.stderr)
                return 3
            rec = None
            error = None
            left = []
            try:
                rec = live_codex.CodexRecorder(sid, raw, recipes_codex.MAX_SECONDS[sid])
                recipes_codex.run(sid, rec)
            except (live_codex.Abort, OSError, subprocess.SubprocessError) as exc:
                error = str(exc)
            finally:
                if rec is not None:
                    left = rec.cleanup()
            truth_path = raw / "truth.jsonl"
            truth = [json.loads(line)["event"] for line in truth_path.read_text().splitlines()
                     if line.strip()] if truth_path.exists() else []
            missing = [p for p in scenario.get("postconditions", []) if p not in truth]
            valid = not error and not missing and not left
            built = None
            if valid:
                try:
                    version = _codex_recorded_version(raw, preflight_version)
                    if version != preflight_version:
                        raise ValueError(f"Codex version mismatch: preflight {preflight_version}, "
                                         f"rollout {version}")
                except (OSError, ValueError) as exc:
                    valid, error = False, str(exc)
                else:
                    dest = scenario["_dir"] / "fixtures" / f"codex-{version}" / recording
                    if dest.exists():
                        valid, error = False, f"fixture destination already exists: {dest.relative_to(root)}"
                    else:
                        try:
                            built = redact.build(raw, dest, sid, set())
                            (dest / "meta.json").write_text(json.dumps(
                                {"codex_cli": version, "recorded": raw.name.rsplit("-", 1)[-1],
                                 "attempt": attempt, "frames": built["frames"],
                                 "catalogue": CATALOGUE_VERSION, "redactor": 2},
                                indent=1, sort_keys=True) + "\n")
                        except redact.Leak as exc:
                            valid, error = False, f"redaction scan: {exc}"
                            shutil.rmtree(dest, ignore_errors=True)
                        except (OSError, ValueError, RuntimeError) as exc:
                            valid, error = False, f"fixture build: {exc}"
                            shutil.rmtree(dest, ignore_errors=True)
            report = {"attempt": attempt, "valid": valid, "error": error,
                      "missing": missing, "cleanup_left": left,
                      "frames": rec.frames if rec else 0, "raw_only": not valid}
            if valid:
                report["fixture"] = str(dest.relative_to(root))
            line = (f"| {stamp} | {sid} | {recording} | {attempt} | "
                    f"{'valid' if valid else 'invalid'} | {report['frames']} | - | "
                    f"{error or ('missing ' + ', '.join(missing) if missing else '')}"
                    f"{' left: ' + ', '.join(left) if left else ''} |")
            log_path.parent.mkdir(parents=True, exist_ok=True)
            if not log_path.exists():
                log_path.write_text("# Recording attempts\n\n| When | Scenario | Copy | Attempt | "
                                    "Result | Frames | Max tokens | Note |\n"
                                    "|---|---|---|---|---|---|---|---|\n")
            with log_path.open("a") as f:
                f.write(line + "\n")
            if raw.exists():
                (raw / "attempt.json").write_text(json.dumps(report, sort_keys=True) + "\n")
            print(json.dumps(dict(report, raw=str(raw)), sort_keys=True))
            if left:
                return 4
            if valid:
                return 0
        return 1
    ok, why = live.load_ok()
    print(f"machine: {why}")
    if not ok:
        print("not recording: the machine is busy", file=sys.stderr)
        return 3
    # Each recording touches only sessions with its own random tag, so two may run at once; more
    # would crowd a shared machine.
    entries = live.listing()
    if entries is None:
        print("not recording: session listing unavailable", file=sys.stderr)
        return 3
    tags = {str(s.get("name", "")).rsplit("-", 1)[-1] for s in entries
            if str(s.get("name", "")).startswith(live.NAME_PREFIX)}
    if len(tags) >= 2:
        print("not recording: two recordings are already running", file=sys.stderr)
        return 3
    version = subprocess.run(["claude", "--version"], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL).stdout.split()[0]
    dest = scenario["_dir"] / "fixtures" / f"claude-code-{version}" / recording
    if dest.exists():
        print(f"not recording: {dest.relative_to(root)} exists", file=sys.stderr)
        return 3
    log_path = root / "docs" / "recordings.md"
    for attempt in range(1, attempts + 1):
        stamp = _time.strftime("%Y%m%dT%H%M%S")
        raw = root / "out" / "raw" / f"{sid}-{recording}-{stamp}"
        rec = live.Recorder(sid, raw, recipes.MAX_SECONDS.get(sid, recipes.DEFAULT_MAX_SECONDS))
        error = None
        try:
            recipes.run(sid, rec)
        except (live.Abort, subprocess.TimeoutExpired) as exc:
            error = str(exc)
        finally:
            left = rec.cleanup()
        truth = [json.loads(line)["event"] for line in
                 (raw / "truth.jsonl").read_text().splitlines() if line.strip()]
        missing = [p for p in scenario.get("postconditions", []) if p not in truth]
        tokens = _max_tokens(raw)
        valid = not error and not missing and not left
        built = None
        if valid:
            try:
                built = redact.build(raw, dest, sid, set(json.loads((raw / "prompts.json")
                                                                    .read_text())))
            except redact.Leak as exc:
                valid, error = False, f"redaction scan: {exc}"
                shutil.rmtree(dest, ignore_errors=True)
            else:
                (dest / "meta.json").write_text(json.dumps(
                    {"claude_code": version, "recorded": stamp, "attempt": attempt,
                     "frames": built["frames"], "max_tokens_per_session": tokens,
                     "catalogue": CATALOGUE_VERSION, "redactor": 2}, indent=1, sort_keys=True) + "\n")
        line = (f"| {stamp} | {sid} | {recording} | {attempt} | "
                f"{'valid' if valid else 'invalid'} | {rec.frames} | {tokens} | "
                f"{error or ('missing ' + ', '.join(missing) if missing else '')}"
                f"{' left: ' + ', '.join(left) if left else ''} |")
        if not log_path.exists():
            log_path.write_text("# Recording attempts\n\n| When | Scenario | Copy | Attempt | "
                                "Result | Frames | Max tokens | Note |\n|---|---|---|---|---|---|---|---|\n")
        with log_path.open("a") as f:
            f.write(line + "\n")
        print(line)
        if left:
            print("sessions left behind; stopping", file=sys.stderr)
            return 4
        if valid:
            return 0
    return 1


def _codex_version(value: object) -> str:
    """Accept only the numeric versions retained by the Codex redactor."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError("invalid Codex CLI version")
    return value


def _codex_recorded_version(raw: Path, fallback: str) -> str:
    """Read version provenance from the final captured frame, never the live HOME."""
    frames = sorted(path for path in (raw / "frames").glob("*") if path.is_dir())
    rollouts = (sorted((frames[-1] / "files/.codex/sessions").glob("*/*/*/rollout-*.jsonl"))
                if frames else [])
    if not rollouts:
        return fallback  # The stdin-wait scenario can have no session yet.
    if len(rollouts) != 1:
        raise ValueError("ambiguous Codex rollout version: multiple rollout files")
    for line in rollouts[0].read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if isinstance(row, dict) and row.get("type") == "session_meta":
            payload = row.get("payload")
            if not isinstance(payload, dict):
                raise ValueError("missing Codex rollout version metadata")
            return _codex_version(payload.get("cli_version"))
    raise ValueError("missing Codex rollout version metadata")


def _max_tokens(raw: Path) -> int:
    best = 0
    for path in raw.glob("frames/*/files/.claude/jobs/*/state.json"):
        try:
            best = max(best, int(json.loads(path.read_text()).get("tokens") or 0))
        except (OSError, ValueError, TypeError):
            continue
    return best


# --- command line ----------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sfc")
    parser.add_argument("--root", type=Path, default=ROOT, help="catalogue root (default: this repo)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sc = sub.add_parser("score")
    sc.add_argument("--detector", required=True)
    sc.add_argument("--scenario", action="append")
    sc.add_argument("--recording", default="eval", choices=["eval", "dev"])
    sc.add_argument("--out", type=Path, help="results folder (default: <root>/results)")
    sc.add_argument("--unfrozen", action="store_true", help="development run; never eligible for board")
    sc.add_argument("--stdout", action="store_true", help="print the result JSON instead")
    sc.add_argument("--isolate", action="store_true",
                    help="run each call under bubblewrap (Linux; what CI does for official rows)")
    sub.add_parser("board")
    rc = sub.add_parser("record", help="maintainers: record a scenario live (starts real sessions)")
    rc.add_argument("scenario")
    rc.add_argument("--recording", required=True, choices=["eval", "dev"])
    rc.add_argument("--attempts", type=int, default=2)
    args = parser.parse_args(argv)
    root = args.root.resolve()

    if args.cmd == "list":
        for sid, s in load_scenarios(root).items():
            recs = {r: len(fixture_dirs(s, r)) for r in ("dev", "eval")}
            kind = "control" if s.get("control") else s.get("class", "?")
            print(f"{sid:5} {kind:8} {s.get('track', 'ranked'):11} {s.get('provenance', '?'):11} "
                  f"dev={recs['dev']} eval={recs['eval']}  {s.get('title', '')}")
        return 0
    if args.cmd == "score":
        if args.recording == "dev" and not args.stdout:
            if args.out is None:
                parser.error("score --recording dev requires --stdout or --out")
            if args.out.resolve().is_relative_to((root / "results").resolve()):
                parser.error("dev results cannot be written under results/; use --stdout or --out elsewhere")
        global ISOLATE
        ISOLATE = args.isolate
        if ISOLATE and not shutil.which("bwrap"):
            print("--isolate needs bubblewrap (bwrap) on Linux", file=sys.stderr)
            return 2
        output_root = (args.out or root / "results").absolute()
        results_root = root / "results"
        official = not args.stdout and (
            output_root.is_relative_to(results_root)
            or output_root.resolve().is_relative_to(results_root.resolve()))
        frozen, diagnostics = ci_checks.validate_bundle(root)
        for message in diagnostics:
            print(message, file=sys.stderr)
        if official and not args.unfrozen and not frozen:
            print("official scoring requires a matching BUNDLE.json; use --unfrozen for development",
                  file=sys.stderr)
            return 2
        try:
            result = score_detector(root, args.detector, args.scenario, args.recording)
        except scoring.InvalidFixture as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if args.unfrozen or not frozen:
            result["unfrozen"] = True
        text = json.dumps(result, indent=1, sort_keys=True) + "\n"
        if args.stdout:
            sys.stdout.write(text)
        else:
            out = (args.out or root / "results") / result["detector"]
            path = out / f"{result['version']}.json"
            if (args.recording == "dev"
                    and path.resolve().is_relative_to((root / "results").resolve())):
                parser.error("dev results cannot be written under results/; use --stdout or --out elsewhere")
            out.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path.relative_to(root) if path.is_relative_to(root) else path}")
            if result["row"]:
                print(json.dumps(result["row"], sort_keys=True))
        return 0
    if args.cmd == "record":
        return record(root, args.scenario, args.recording, args.attempts)
    if args.cmd == "board":
        try:
            text = board(root)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        (root / "results").mkdir(exist_ok=True)
        (root / "results" / "scoreboard.md").write_text(text, encoding="utf-8")
        sys.stdout.write(text)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
