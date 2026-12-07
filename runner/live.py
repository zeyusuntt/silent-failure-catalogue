"""Live recording primitives for Claude Code background sessions (SPEC.md section 9).

Everything that touches real sessions goes through `Recorder`, which enforces the safety rules:

- it only launches throwaway sessions whose names it chose (`sfc-rec-<scenario>-<role>-<random>`),
  in one scratch workspace, with Remote Control and push notices disabled, and permission
  prompts disabled except in S03; it checks each session's effective flags once it appears;
- it signals, stops or removes only sessions in its own ledger, and kills a process only when the
  session list names that pid for a ledger id, `ps` shows it is `claude bg-spare`, and its start time
  equals the one recorded from a coherent frame, with its session file naming the ledger session;
- it caps wall time and tokens, and its `cleanup` stops and removes every ledger session;
- a frame copies only ledger sessions' files and listing entries, never another session's.

Standard library only. Raw frames go to a folder outside git; `redact.py` turns them into fixtures.
"""

from __future__ import annotations

import copy
import json
import os
import random
import shutil
import signal
import string
import subprocess
import time
from pathlib import Path

WORKSPACE = Path("/private/tmp/ap-demo")  # `claude --bg` runs only in a trusted folder; this exact path is trusted
CLAUDE_HOME = Path.home() / ".claude"
TOKEN_CEILING = 300_000
SAFE_SETTINGS = {"remoteControlAtStartup": False, "inputNeededNotifEnabled": False,
                 "agentPushNotifEnabled": False}
NAME_PREFIX = "sfc-rec-"


class Abort(RuntimeError):
    pass


def _run(argv: list[str], timeout: float = 30, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          timeout=timeout, cwd=str(cwd) if cwd else None)


def listing(all_sessions: bool = True) -> list[dict] | None:
    argv = ["claude", "agents", "--json"] + (["--all"] if all_sessions else [])
    try:
        out = _run(argv, timeout=30)
        if out.returncode != 0:
            return None
        data = json.loads(out.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return [s for s in data if isinstance(s, dict)] if isinstance(data, list) else None


def proc_command(pid: int) -> str:
    return _run(["ps", "-o", "command=", "-p", str(pid)], timeout=10).stdout.strip()


def proc_start(pid: int) -> str:
    return _run(["ps", "-o", "lstart=", "-p", str(pid)], timeout=10).stdout.strip()


def load_ok() -> tuple[bool, str]:
    """A recording is a light job (two or three throwaway haiku sessions, mostly waiting, well under
    1 GB), so it is not routed through the machine's heavy-job limiter. It still needs memory free
    over 30% and the internal disk over its 15 GB floor."""
    load = float(_run(["sysctl", "-n", "vm.loadavg"]).stdout.strip("{} \n").split()[0])
    free_line = _run(["memory_pressure", "-Q"]).stdout.strip().splitlines()[-1]
    free = int(free_line.rsplit(" ", 1)[-1].rstrip("%"))
    disk_gib = shutil.disk_usage(str(Path.home())).free / (1 << 30)
    ok = free > 30 and disk_gib > 15
    return ok, f"load {load}, memory free {free}%, disk free {disk_gib:.1f} GiB"


class Recorder:
    def __init__(self, scenario_id: str, raw_dir: Path, max_seconds: float):
        tag = "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(5))
        self.sid = scenario_id.lower()
        self.tag = tag
        self.raw = raw_dir
        self.raw.mkdir(parents=True, exist_ok=False)
        self.deadline = time.time() + max_seconds
        self.ledger: dict[str, dict] = {}  # role -> {"name", "id", "session", "pids": {pid: start}}
        self.prompts: set[str] = set()  # task texts we sent: the redactor may keep these verbatim
        self.frames = 0
        self.wait_capture_start: float | None = None
        self._frame_snapshot: tuple[list[dict], dict[str, dict | None]] = ([], {})
        self._predicate_snapshot: tuple[list[dict], dict[str, dict | None]] | None = None
        self.truth_file = open(self.raw / "truth.jsonl", "a", encoding="utf-8")
        self.log_file = open(self.raw / "recorder.log", "a", encoding="utf-8")
        WORKSPACE.mkdir(parents=True, exist_ok=True)

    # --- logging ----------------------------------------------------------------------------

    def log(self, **kw) -> None:
        kw["t"] = time.time()
        self.log_file.write(json.dumps(kw, sort_keys=True) + "\n")
        self.log_file.flush()

    def truth(self, event: str, role: str, t: float | None = None, **extra) -> float:
        if t is None:
            t = time.time()
        elif event in {"prompt_open", "hang_start", "loop_eligible"}:
            extra["anchored"] = True
        self.truth_file.write(json.dumps({"t": t, "event": event, "worker": role, **extra},
                                         sort_keys=True) + "\n")
        self.truth_file.flush()
        self.log(truth=event, role=role)
        return t

    # --- names and launch -------------------------------------------------------------------

    def name(self, role: str) -> str:
        return f"{NAME_PREFIX}{self.sid}-{role}-{self.tag}"

    def settings_file(self, role: str, allow: list[str], mode: str = "dontAsk") -> Path:
        path = WORKSPACE / f"{self.name(role)}.settings.json"
        data = dict(SAFE_SETTINGS, permissions={"allow": allow, "defaultMode": mode})
        path.write_text(json.dumps(data))
        return path

    def launch_argv(self, role: str, allow: list[str], task: str,
                    mode: str = "dontAsk") -> list[str]:
        """The command that starts one throwaway session (run by us or by a supervisor). `mode`
        is `dontAsk` (no prompt can appear) except where a scenario needs a real permission prompt
        (S03); with Remote Control and push notices off, such a prompt reaches nobody."""
        self.expect(role)
        self.ledger[role]["mode"] = mode
        settings = self.settings_file(role, allow, mode)
        self.prompts.add(task)
        return ["claude", "--bg", "-n", self.name(role), "--model", "haiku", "--effort", "low",
                "--permission-mode", mode, "--setting-sources", "local",
                "--settings", str(settings), task]

    def expect(self, role: str) -> None:
        """Put a role in the ledger before it exists (a supervisor will launch it)."""
        self.ledger.setdefault(role, {"name": self.name(role), "id": None, "session": None,
                                      "pids": {}})

    def launch(self, role: str, allow: list[str], task: str) -> str:
        self.expect(role)
        out = _run(self.launch_argv(role, allow, task), timeout=60, cwd=WORKSPACE)
        self.log(launch=role, rc=out.returncode, stdout=out.stdout[-300:], stderr=out.stderr[-300:])
        if out.returncode != 0:
            raise Abort(f"launch of {role} failed: {out.stderr.strip()[:200]}")
        return self.resolve(role, timeout=60)["id"]

    def resolve(self, role: str, timeout: float = 120) -> dict:
        """Wait until the role's session is listed; fill its id and session id; check its flags."""
        entry = self.ledger[role]
        end = time.time() + timeout
        while time.time() < end:
            entries = listing()
            if entries is None:
                raise Abort(f"resolve {role}: session listing unavailable")
            for s in entries:
                if s.get("name") == entry["name"]:
                    if s.get("cwd") != str(WORKSPACE):
                        raise Abort(f"{role}: listed in an unexpected folder")
                    entry["id"], entry["session"] = s.get("id"), s.get("sessionId")
                    self._check_flags(role)
                    self.log(resolved=role, id=entry["id"])
                    return entry
            time.sleep(1)
        raise Abort(f"{role} never appeared in the session list")

    def _check_flags(self, role: str) -> bool:
        state = self.job_state(role)
        if state is None:
            return False  # job file not written yet; bounded grace checked at each frame
        flags = state.get("respawnFlags") or []
        if state.get("bridgeSessionId"):
            raise Abort(f"{role} is attached to Remote Control")
        mode = self.ledger[role].get("mode", "dontAsk")
        if not isinstance(flags, list) or not all(isinstance(f, str) for f in flags):
            raise Abort(f"{role} runs without the safe flags: {flags}")
        values = {}
        for option in ("--setting-sources", "--permission-mode", "--settings"):
            if flags.count(option) != 1 or flags.index(option) + 1 >= len(flags):
                raise Abort(f"{role} runs without the safe flags: {flags}")
            values[option] = flags[flags.index(option) + 1]
        if values["--setting-sources"] != "local" or values["--permission-mode"] != mode:
            raise Abort(f"{role} runs without the safe flags: {flags}")
        path = Path(values["--settings"])
        if not path.is_absolute():
            path = WORKSPACE / path
        try:
            settings = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            raise Abort(f"{role}: cannot verify safety settings: {exc}") from exc
        if not isinstance(settings, dict) or any(settings.get(k) is not False
                                                  for k in SAFE_SETTINGS):
            raise Abort(f"{role}: Remote Control and notices must all be disabled")
        return True

    def job_state(self, role: str) -> dict | None:
        if self._predicate_snapshot is not None:
            return copy.deepcopy(self._predicate_snapshot[1].get(role))
        sid = self.ledger.get(role, {}).get("id")
        if not sid:
            return None
        try:
            state = json.loads((CLAUDE_HOME / "jobs" / sid / "state.json").read_text())
            return state if isinstance(state, dict) else None
        except (OSError, ValueError):
            return None

    def entry(self, role: str) -> dict | None:
        sid = self.ledger[role]["id"]
        entries = self._predicate_snapshot[0] if self._predicate_snapshot is not None else listing()
        if entries is None:
            raise Abort(f"{role}: session listing unavailable")
        for s in entries:
            if s.get("id") == sid and sid:
                return copy.deepcopy(s) if self._predicate_snapshot is not None else s
        return None

    # --- faults -----------------------------------------------------------------------------

    def _note_pids(self, entries: list[dict]) -> None:
        for role, led in self.ledger.items():
            for s in entries:
                pid = s.get("pid")
                if s.get("id") == led["id"] and isinstance(pid, int) and pid not in led["pids"]:
                    led["pids"][pid] = proc_start(pid)

    def kill(self, role: str) -> float:
        led = self.ledger[role]
        entry = self.entry(role)
        pid = entry.get("pid") if entry else None
        if not isinstance(pid, int) or pid <= 1:
            raise Abort(f"kill {role}: no pid listed")
        if pid not in led["pids"]:
            self.frame()  # only a coherent frame may establish this process identity
        current = self.entry(role)
        if not current or current.get("pid") != pid or not led["pids"].get(pid):
            raise Abort(f"kill {role}: pid {pid} has no stable identity from a coherent frame")
        command = proc_command(pid)
        words = command.split()
        # A fresh background session runs as `claude bg-spare`; one the daemon respawned after a
        # crash runs under another command line. Either way its parent is the session's own
        # `claude bg-pty-host`, which is what makes it a background session's process.
        ppid = _run(["ps", "-o", "ppid=", "-p", str(pid)], timeout=10).stdout.strip()
        parent = proc_command(int(ppid)).split() if ppid.isdigit() else []
        self.log(kill_check=role, command=command[:120], parent=" ".join(parent[:2]))
        # Seen on 2.1.318: a fresh one is `claude bg-spare ...` under `claude bg-pty-host`; a
        # respawned one is `<path>/claude --resume ...` under `<path>/claude --bg-pty-host`.
        is_claude = bool(words) and os.path.basename(words[0]) == "claude"
        pty_parent = (len(parent) >= 2 and os.path.basename(parent[0]) == "claude"
                      and parent[1].lstrip("-") == "bg-pty-host")
        if not is_claude or not (words[1:2] == ["bg-spare"] or pty_parent):
            raise Abort(f"kill {role}: pid {pid} is not a background session process")
        if proc_start(pid) != led["pids"][pid]:
            raise Abort(f"kill {role}: pid {pid} was reused")
        session_file = CLAUDE_HOME / "sessions" / f"{pid}.json"
        try:
            if not session_file.is_file():
                raise Abort(f"kill {role}: pid {pid} has no regular session file")
            session = json.loads(session_file.read_text())
        except (OSError, ValueError) as exc:
            raise Abort(f"kill {role}: cannot verify pid {pid} session ownership") from exc
        if not led.get("session") or not isinstance(session, dict) or \
                session.get("sessionId") != led["session"]:
            raise Abort(f"kill {role}: pid {pid} does not belong to the ledger session")
        if pid == os.getpid() or pid == os.getppid():
            raise Abort("refusing to kill the recorder or its parent")
        os.kill(pid, signal.SIGKILL)
        return self.truth("kill", role, pid_seen=True)

    def _verb(self, verb: str, role: str) -> float:
        sid = self.ledger[role]["id"]
        if not sid:
            raise Abort(f"{verb} {role}: not resolved")
        out = _run(["claude", verb, sid], timeout=60)
        self.log(verb=verb, role=role, rc=out.returncode, out=(out.stdout + out.stderr)[-200:])
        if verb == "rm" and out.returncode != 0:
            raise Abort(f"remove {role} failed: {out.stderr.strip()[:200]}")
        return self.truth(verb, role)

    def stop(self, role: str) -> float:
        return self._verb("stop", role)

    def remove(self, role: str) -> float:
        t = self._verb("rm", role)
        self.ledger[role]["removed"] = True
        return t

    # --- waiting and frames -----------------------------------------------------------------

    def wait(self, predicate, timeout: float, step: float = 2.0, what: str = "") -> bool:
        """Wait for a predicate on a captured frame; remember that frame's capture start."""
        self.wait_capture_start = None
        end = time.time() + timeout
        while time.time() < end:
            start = self.frame()
            if start is not None:
                previous = self._predicate_snapshot
                self._predicate_snapshot = self._frame_snapshot
                try:
                    matched = predicate(self)
                finally:
                    self._predicate_snapshot = previous
                if matched:
                    self.wait_capture_start = start
                    self.log(waited=what, ok=True)
                    return True
            time.sleep(step)
        self.log(waited=what, ok=False)
        return False

    def observe(self, seconds: float, step: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            self.frame()
            time.sleep(step)

    def frame(self) -> float | None:
        """One coherent frame of the ledger sessions: listings before and after the file copy
        must agree on identity and state, including the plain listing and copied jobs;
        otherwise try again, up to 3 times."""
        if time.time() > self.deadline:
            raise Abort("recording ran past its time limit")
        for role, led in self.ledger.items():
            if led.get("id") and not led.get("removed"):
                if self._check_flags(role):
                    led["missing_job_frames"] = 0
                else:
                    led["missing_job_frames"] = led.get("missing_job_frames", 0) + 1
                    if led["missing_job_frames"] >= 3:
                        raise Abort(f"{role}: job file still missing three frames after resolution")
        folder = self.raw / "frames" / f"{self.frames:05d}"
        for attempt in range(3):
            start = time.time()
            before_all, before = listing(True), listing(False)
            if before_all is None or before is None:
                self.log(incoherent_frame=self.frames, attempt=attempt, listing_unavailable=True)
                continue
            mine_before = self._mine(before_all)
            if folder.exists():
                shutil.rmtree(folder)
            (folder / "files").mkdir(parents=True)
            self._copy_files(folder / "files")
            after_all = listing(True)
            if after_all is None:
                self.log(incoherent_frame=self.frames, attempt=attempt, listing_unavailable=True)
                continue
            mine_after = self._mine(after_all)
            mine_plain = self._mine(before)
            end = time.time()
            identity = self._identity(mine_after)
            if self._identity(mine_before) == identity and \
                    all(s in identity for s in self._identity(mine_plain)) and \
                    self._states_agree(folder / "files", mine_after):
                self._note_pids(mine_after)
                # A frame is stamped at its capture end: by then everything in it was true.
                meta = {"t": end, "captured": [start, end], "attempt": attempt,
                        "commands": {"claude agents --json --all": json.dumps(mine_after),
                                     "claude agents --json": json.dumps(mine_plain)},
                        "procs": sorted({s["pid"] for s in mine_after
                                         if isinstance(s.get("pid"), int)})}
                (folder / "frame.json").write_text(json.dumps(meta, sort_keys=True))
                self.frames += 1
                self._check_tokens(folder / "files")
                jobs = {}
                for role, led in self.ledger.items():
                    job = None
                    if led.get("id"):
                        path = folder / "files" / ".claude" / "jobs" / led["id"] / "state.json"
                        try:
                            state = json.loads(path.read_text())
                            job = state if isinstance(state, dict) else None
                        except (OSError, ValueError):
                            pass
                    jobs[role] = job
                self._frame_snapshot = (copy.deepcopy(mine_after), jobs)
                return start
            self.log(incoherent_frame=self.frames, attempt=attempt)
        shutil.rmtree(folder, ignore_errors=True)
        self.log(dropped_frame=self.frames)

    def _mine(self, entries: list[dict]) -> list[dict]:
        names = {led["name"] for led in self.ledger.values()}
        ids = {led["id"] for led in self.ledger.values() if led["id"]}
        return [s for s in entries if s.get("name") in names or s.get("id") in ids]

    @staticmethod
    def _identity(entries: list[dict]) -> list:
        return sorted((s.get("id"), s.get("pid"), s.get("startedAt"), s.get("state"))
                      for s in entries)

    def _states_agree(self, files: Path, entries: list[dict]) -> bool:
        """Reject job files that contradict the listing in the same frame.

        The pairs seen in 2,250 frames recorded on 2026-12-04 (Claude Code 2.1.318): a crashed
        or stopped job never has a pid in the listing; a done job sits beside a done listing,
        with its idle process's pid or without one; a stopped job beside a stopped listing. So a
        crashed or stopped job with a live pid, a done or stopped job beside a working or blocked
        listing, and a working job absent from the listing are stale reads."""
        by_id = {s.get("id"): s for s in entries}
        for led in self.ledger.values():
            if not led.get("id") or led.get("removed"):
                continue
            path = files / ".claude" / "jobs" / led["id"] / "state.json"
            try:
                job = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            s = by_id.get(led["id"])
            pid = (s or {}).get("pid")
            state = job.get("state") if isinstance(job, dict) else None
            if state in ("crashed", "stopped") and type(pid) is int and pid > 1:
                return False
            if state in ("done", "stopped") and (s or {}).get("state") in ("working", "blocked"):
                return False
            if state == "working" and s is None:
                return False
        return True

    def _copy_files(self, dest: Path) -> None:
        for led in self.ledger.values():
            sid, session = led.get("id"), led.get("session")
            if sid:
                job = CLAUDE_HOME / "jobs" / sid
                for name in ("state.json", "timeline.jsonl"):
                    if (job / name).is_file():
                        target = dest / ".claude" / "jobs" / sid / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(job / name, target)
            if session:
                for tp in (CLAUDE_HOME / "projects").glob(f"*/{session}.jsonl"):
                    target = dest / ".claude" / "projects" / tp.parent.name / tp.name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(tp, target)
                for pattern in ("agent-*.jsonl", "agent-*.meta.json"):
                    for path in (CLAUDE_HOME / "projects").glob(
                            f"*/{session}/subagents/{pattern}"):
                        if path.is_file():
                            target = dest / ".claude" / path.relative_to(CLAUDE_HOME)
                            target.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(path, target)
        # The per-process session files (`<pid>.json`) of ledger sessions: tools read them to tell a
        # live session from an ended one. Never the `.key` files next to them, which hold tokens.
        sessions = {led.get("session") for led in self.ledger.values() if led.get("session")}
        for path in (CLAUDE_HOME / "sessions").glob("*.json"):
            try:
                if json.loads(path.read_text()).get("sessionId") not in sessions:
                    continue
            except (OSError, ValueError, AttributeError):
                continue
            target = dest / ".claude" / "sessions" / path.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)

    def _check_tokens(self, files: Path) -> None:
        for path in files.glob(".claude/jobs/*/state.json"):
            try:
                tokens = json.loads(path.read_text()).get("tokens") or 0
            except (OSError, ValueError):
                continue
            if tokens > TOKEN_CEILING:
                raise Abort(f"token ceiling passed: {tokens}")

    # --- cleanup ----------------------------------------------------------------------------

    def cleanup(self) -> list[str]:
        """Attempt every stop and removal; report sessions still listed or unverified."""
        for role, led in self.ledger.items():
            if not led["id"]:
                entries = listing()
                if entries is None:
                    self.log(cleanup_resolve=role, error="session listing unavailable")
                for s in entries or []:
                    if s.get("name") == led["name"]:
                        led["id"] = s.get("id")
            if led["id"]:
                for verb in ("stop", "rm"):
                    try:
                        out = _run(["claude", verb, led["id"]], timeout=60)
                    except (OSError, subprocess.SubprocessError) as exc:
                        self.log(cleanup_role=role, verb=verb, error=str(exc))
                    else:
                        self.log(cleanup_role=role, verb=verb, rc=out.returncode,
                                 out=(out.stdout + out.stderr)[-200:])
        entries = None
        for attempt in range(3):
            entries = listing()
            if entries is not None:
                break
            self.log(cleanup_verify=attempt, error="session listing unavailable")
        left = [led["name"] for led in self.ledger.values()
                if entries is None or any(s.get("name") == led["name"]
                                          or (led["id"] and s.get("id") == led["id"])
                                          for s in entries)]
        for path in WORKSPACE.glob(f"{NAME_PREFIX}{self.sid}-*-{self.tag}.settings.json"):
            path.unlink()
        ledger = {role: {k: led[k] for k in ("name", "id", "session")}
                  for role, led in self.ledger.items()}
        (self.raw / "ledger.json").write_text(json.dumps(ledger, indent=1, sort_keys=True))
        (self.raw / "prompts.json").write_text(json.dumps(sorted(self.prompts), indent=1))
        self.log(cleanup_left=left)
        self.truth_file.close()
        self.log_file.close()
        return left
