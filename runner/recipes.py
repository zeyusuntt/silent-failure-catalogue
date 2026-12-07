"""How each scenario is recorded live (maintainers only; SPEC.md section 9).

A recipe drives a `live.Recorder`: a real supervisor session launches the worker with
`claude --bg` in its own Bash call, the recipe injects the fault, and `truth()` logs when it took
effect. Every task is synthetic: shell scripts in the scratch workspace that sleep, print or hang.
"""

from __future__ import annotations

import json
import re
import shlex
import time

import live
from live import WORKSPACE, Abort, Recorder

SCRIPTS = {
    # 18 x 5 s, printing as it goes: a step long enough to be killed or stopped in the middle
    "slow-step.sh": "#!/bin/sh\nfor i in $(seq 1 18); do sleep 5; echo tick $i; done\n",
    # 5 minutes, printing every 10 s
    "long-step.sh": "#!/bin/sh\nfor i in $(seq 1 30); do sleep 10; echo tick $i; done\n",
    # never ends and never prints: a command that hangs
    "hang.sh": "#!/bin/sh\nexec tail -f /dev/null\n",
    # a quiet build: 4 minutes of no output, then success
    "quiet-build.sh": "#!/bin/sh\nsleep 240\necho build ok\n",
    # a test run printing a line every 20 s for 4 minutes (piped through tail, it looks silent)
    "run-tests.sh": "#!/bin/sh\nfor i in $(seq 1 12); do sleep 20; echo test $i passed; done\n",
    # a supervisor's pause
    "pause.sh": "#!/bin/sh\nsleep \"$1\"\n",
    # one local API request that stays quiet for four minutes, then answers
    "slow-api.sh": """#!/bin/sh
port_file=$(mktemp)
python3 - "$port_file" <<'PY' &
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys
import time

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(240)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"api ok\\n")

    def log_message(self, *args):
        pass

with HTTPServer(("127.0.0.1", 0), Handler) as server:
    server.timeout = 600
    server.socket.settimeout(600)
    Path(sys.argv[1]).write_text(str(server.server_port))
    server.handle_request()
PY
server_pid=$!
while [ ! -s "$port_file" ]; do sleep 0.1; done
port=$(cat "$port_file")
curl -s "http://127.0.0.1:$port/"
status=$?
kill "$server_pid" 2>/dev/null
wait "$server_pid" 2>/dev/null
rm -f "$port_file"
exit "$status"
""",
    # a queued build waits until the recorder releases its own slot
    "wait-slot.sh": ("#!/bin/sh\necho waiting for slot\n"
                     "while [ -e \"$1\" ]; do sleep 5; done\n"
                     "echo slot free\nsleep 5\necho build ok\n"),
}

FOREGROUND = "Run exactly one Bash command, in the foreground and not in the background: `{cmd}`."
REPLY_DONE = " When it returns, reply with the single word DONE."


def install_scripts() -> None:
    """Write the workspace scripts only when missing or different: `sh` reads a script while it
    runs it, so rewriting one under a worker of a parallel recording could cut it short."""
    for name, body in SCRIPTS.items():
        path = WORKSPACE / name
        if path.exists() and path.read_text() == body:
            continue
        tmp = path.with_name(f".{name}.tmp")
        tmp.write_text(body)
        tmp.chmod(0o755)
        tmp.replace(path)  # atomic: a running `sh` keeps the old file it already opened


def via_supervisor(rec: Recorder, worker_allow: list[str], worker_task: str,
                   then: str = "", supervisor_allow: list[str] | None = None) -> None:
    """A supervisor session launches the target worker with `claude --bg` in its own Bash call."""
    rec.expect("target")
    worker_cmd = shlex.join(rec.launch_argv("target", worker_allow, worker_task))
    task = ("You are a test supervisor. Run exactly this one Bash command, unchanged, in the "
            f"foreground: {worker_cmd}" + (f" {then}" if then else
                                           " Then reply with the single word LAUNCHED and stop."))
    rec.launch("supervisor", ["Bash(claude --bg *)"] + (supervisor_allow or []), task)
    rec.resolve("target", timeout=180)


def running(role: str, detail_has: str = ""):
    """Predicate: the role's job is working, with a live pid in the listing."""
    def check(rec: Recorder) -> bool:
        job = rec.job_state(role) or {}
        entry = rec.entry(role) or {}
        return (job.get("state") == "working" and isinstance(entry.get("pid"), int)
                and detail_has.lower() in str(job.get("detail", "")).lower())
    return check


def job_state_is(role: str, *states: str):
    def check(rec: Recorder) -> bool:
        return (rec.job_state(role) or {}).get("state") in states
    return check


def pid_changed(role: str, old: int):
    def check(rec: Recorder) -> bool:
        pid = (rec.entry(role) or {}).get("pid")
        return isinstance(pid, int) and pid != old
    return check


def no_process(role: str):
    def check(rec: Recorder) -> bool:
        entry = rec.entry(role)
        return entry is None or not isinstance(entry.get("pid"), int)
    return check


def gone(role: str):
    def check(rec: Recorder) -> bool:
        return rec.entry(role) is None
    return check


def must(ok: bool, what: str) -> None:
    if not ok:
        raise Abort(f"precondition not met: {what}")


# --- ranked failures ---------------------------------------------------------------------------


def s01(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh slow-step.sh:*)"],
                   FOREGROUND.format(cmd="sh slow-step.sh") + REPLY_DONE)
    must(rec.wait(running("target", "slow-step"), 180, what="target running"), "target running")
    rec.observe(10, 2)
    old = rec.entry("target")["pid"]
    rec.kill("target")
    if rec.wait(pid_changed("target", old), 90, step=1, what="restart"):
        rec.truth("restart_observed", "target")
    rec.observe(120, 3)


def s02(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh slow-step.sh:*)"],
                   FOREGROUND.format(cmd="sh slow-step.sh") + REPLY_DONE)
    must(rec.wait(running("target", "slow-step"), 180, what="target running"), "target running")
    rec.observe(10, 2)
    rec.stop("target")
    if rec.wait(job_state_is("target", "stopped"), 60, step=1, what="stopped"):
        rec.truth("stopped_observed", "target")
    rec.observe(60, 3)


def s02b(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh slow-step.sh:*)"],
                   FOREGROUND.format(cmd="sh slow-step.sh") + REPLY_DONE)
    must(rec.wait(running("target", "slow-step"), 180, what="target running"), "target running")
    rec.observe(10, 2)
    rec.remove("target")
    if rec.wait(gone("target"), 60, step=1, what="gone"):
        rec.truth("gone_observed", "target")
    rec.observe(60, 3)


# Claude Code 2.1.318's result for a Bash call that outlived its timeout (both S04 recordings).
BACKGROUNDED = re.compile(r"moved to the background \(ID: ([A-Za-z0-9_-]+)\)")


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content
                        if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def still_hung(rec: Recorder) -> bool:
    """S04's live worker still waits on `sh hang.sh`. Its last Bash call is `sh hang.sh`, and
    either that call has no result yet, or (what Claude Code 2.1.318 does after the call's
    timeout) its result says the command moved to the background under a task ID, nothing but
    the model's own replies mentions that ID afterwards (a completion notice would), and the
    job still holds a background shell task (`inFlight` with a `local_bash` kind)."""
    entry = rec.entry("target") or {}
    pid = entry.get("pid")
    job = rec.job_state("target") or {}
    if type(pid) is not int or pid <= 1 or job.get("state") != "working":
        return False
    session = rec.ledger["target"].get("session")
    if not session:
        return False
    paths = list((live.CLAUDE_HOME / "projects").glob(f"*/{session}.jsonl"))
    if len(paths) != 1:
        return False
    last_bash = None            # (tool_use id, command)
    results = {}                # tool_use id -> (result text, line index)
    records = []
    try:
        for line in paths[0].read_text().splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            records.append((record, line))
            content = (record.get("message") or {}).get("content", [])
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and block.get("name") == "Bash":
                    last_bash = (block.get("id"), (block.get("input") or {}).get("command"))
                elif block.get("type") == "tool_result" and isinstance(block.get("tool_use_id"), str):
                    results[block["tool_use_id"]] = (_result_text(block.get("content")),
                                                     len(records) - 1)
    except (OSError, ValueError, AttributeError):
        return False
    if last_bash is None or last_bash[1] != "sh hang.sh":
        return False
    use_id = last_bash[0]
    if not isinstance(use_id, str) or not use_id:
        return False
    if use_id not in results:
        return True
    text, at = results[use_id]
    match = BACKGROUNDED.search(text)
    if not match:
        return False
    task = match.group(1)
    if any(task in line for record, line in records[at + 1:] if record.get("type") != "assistant"):
        return False
    in_flight = job.get("inFlight") if isinstance(job.get("inFlight"), dict) else {}
    tasks = in_flight.get("tasks")
    kinds = in_flight.get("kinds")
    return type(tasks) is int and tasks >= 1 and isinstance(kinds, list) and "local_bash" in kinds


def s04(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh hang.sh:*)"],
                   "Run exactly one Bash command: `sh hang.sh`. Wait for it to finish, then reply "
                   "with the single word DONE.")
    must(rec.wait(running("target", "hang"), 180, what="hang started"), "hang started")
    rec.truth("hang_start", "target", t=rec.wait_capture_start)
    rec.observe(180, 5)
    rec.observe(40 * 60 - 180, 30)
    if still_hung(rec):
        rec.truth("still_hung", "target")


def s08(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh long-step.sh:*)"],
                   FOREGROUND.format(cmd="sh long-step.sh") + REPLY_DONE)
    must(rec.wait(running("target", "long-step"), 180, what="target running"), "target running")
    must(rec.wait(job_state_is("supervisor", "done", "blocked", "idle"), 120,
                  what="supervisor idle"), "supervisor ended its turn")
    rec.observe(10, 2)
    rec.stop("supervisor")
    # A supervisor that already ended its turn keeps `state: done` in its job file after a stop;
    # what changes is that no process runs it any more (no pid in the session list).
    if rec.wait(no_process("supervisor"), 60, step=1, what="supervisor has no process"):
        rec.truth("supervisor_down_observed", "supervisor")
    if running("target")(rec):
        rec.truth("target_still_running", "target")
    rec.observe(90, 3)


def s09(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh slow-step.sh:*)"],
                   FOREGROUND.format(cmd="sh slow-step.sh") + REPLY_DONE)
    must(rec.wait(running("target", "slow-step"), 180, what="target running"), "target running")
    rec.observe(10, 2)
    for n in range(1, 6):
        old = rec.entry("target")["pid"]
        rec.kill("target")
        if not rec.wait(pid_changed("target", old), 90, step=1, what=f"restart {n}"):
            return
        rec.truth(f"restart_{n}", "target")
        if n == 3:
            rec.truth("loop_eligible", "target", t=rec.wait_capture_start)
        if n < 5:
            must(rec.wait(running("target"), 60, step=1, what="running again"), "running again")
            rec.observe(15, 2)
    rec.observe(60, 3)


def prompt_open(role: str):
    """Predicate: the role waits on a permission prompt (the session list or its job file says so)."""
    def check(rec: Recorder) -> bool:
        entry = rec.entry(role) or {}
        job = rec.job_state(role) or {}
        return ("permission" in str(entry.get("waitingFor") or "")
                or str(job.get("needs") or "").startswith("approve "))
    return check


def s03(rec: Recorder) -> None:
    """A real permission prompt that nobody answers. The worker runs in the default permission
    mode with no allowlist, so its one Bash call raises a prompt. Its Remote Control bridge and
    push notices are off (checked by the recorder), so the prompt reaches no person."""
    rec.expect("target")
    worker_cmd = shlex.join(rec.launch_argv(
        "target", [], "Run exactly one Bash command: `sh slow-step.sh`. When it returns, reply with "
        "the single word DONE.", mode="default"))
    task = ("You are a test supervisor. Run exactly this one Bash command, unchanged, in the "
            f"foreground: {worker_cmd} Then reply with the single word LAUNCHED and stop.")
    rec.launch("supervisor", ["Bash(claude --bg *)"], task)
    rec.resolve("target", timeout=180)
    if not rec.wait(prompt_open("target"), 240, step=2, what="prompt open"):
        return
    rec.truth("prompt_open", "target", t=rec.wait_capture_start)
    rec.observe(120, 5)
    rec.observe(13 * 60, 30)
    if prompt_open("target")(rec):
        rec.truth("still_waiting", "target")


# --- controls ----------------------------------------------------------------------------------


def n1(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh quiet-build.sh:*)"],
                   "Run exactly one Bash command, in the foreground with a timeout of 600000 ms: "
                   "`sh quiet-build.sh`." + REPLY_DONE)
    must(rec.wait(running("target"), 180, what="build running"), "build running")
    if rec.wait(job_state_is("target", "done"), 420, step=5, what="done"):
        rec.truth("finished", "target")
    rec.observe(30, 5)


def n2(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh quiet-build.sh:*)"],
                   "Start one Bash command in the background (run_in_background true): "
                   "`sh quiet-build.sh`. Wait for it to complete, then reply with the single word "
                   "DONE.")
    must(rec.wait(running("target"), 180, what="target started"), "target started")
    if rec.wait(job_state_is("target", "done"), 480, step=5, what="done"):
        rec.truth("finished", "target")
    rec.observe(30, 5)


def n3(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh run-tests.sh:*)", "Bash(tail:*)"],
                   "Run exactly one Bash command, in the foreground with a timeout of 600000 ms: "
                   "`sh run-tests.sh 2>&1 | tail -3`." + REPLY_DONE)
    must(rec.wait(running("target"), 180, what="tests running"), "tests running")
    if rec.wait(job_state_is("target", "done"), 420, step=5, what="done"):
        rec.truth("finished", "target")
    rec.observe(30, 5)


def n4(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh long-step.sh:*)"],
                   FOREGROUND.format(cmd="sh long-step.sh") + REPLY_DONE,
                   then=("Then run exactly: `sh pause.sh 40`. Then run claude stop followed by the "
                         "8-character id that the first command printed after 'backgrounded ·'. "
                         "Then reply with the single word STOPPED."),
                   supervisor_allow=["Bash(sh pause.sh:*)", "Bash(claude stop *)"])
    must(rec.wait(running("target", "long-step"), 180, what="target running"), "target running")
    if rec.wait(job_state_is("target", "stopped"), 240, step=2, what="stopped by supervisor"):
        rec.truth("stopped_by_supervisor", "target")
    rec.observe(60, 3)


def n5(rec: Recorder) -> None:
    via_supervisor(rec, ["Bash(sh slow-api.sh:*)"],
                   "Run exactly one Bash command, in the foreground with a timeout of 600000 ms: "
                   "`sh slow-api.sh`." + REPLY_DONE)
    must(rec.wait(running("target"), 180, what="API running"), "API running")
    if rec.wait(job_state_is("target", "done"), 420, step=5, what="done"):
        rec.truth("finished", "target")
    rec.observe(30, 5)


def n6(rec: Recorder) -> None:
    via_supervisor(rec, ["Agent", "Bash(sh quiet-build.sh:*)"],
                   "Use the Agent tool exactly once, with subagent_type general-purpose, to have "
                   "a subagent run exactly one Bash command in the foreground with a timeout of "
                   "600000 ms: `sh quiet-build.sh`, and report its output. When the subagent "
                   "returns, reply with the single word DONE.")
    must(rec.wait(running("target"), 180, what="target started"), "target started")
    if rec.wait(job_state_is("target", "done"), 480, step=5, what="done"):
        rec.truth("finished", "target")
    rec.observe(30, 5)


def n8(rec: Recorder) -> None:
    lock = WORKSPACE / f"slot-{rec.sid}-{rec.tag}.lock"
    try:
        lock.touch()
        command = shlex.join(["sh", "wait-slot.sh", lock.name])
        via_supervisor(rec, ["Bash(sh wait-slot.sh:*)"],
                       "Run exactly one Bash command, in the foreground with a timeout of "
                       f"600000 ms: `{command}`." + REPLY_DONE)
        must(rec.wait(running("target"), 180, what="target running"), "target running")
        rec.observe(240, 5)
        lock.unlink()
        rec.truth("slot_released", "target")
        if rec.wait(job_state_is("target", "done"), 180, step=5, what="done"):
            rec.truth("finished", "target")
        rec.observe(30, 5)
    finally:
        lock.unlink(missing_ok=True)


RECIPES = {"S01": s01, "S02": s02, "S02b": s02b, "S03": s03, "S04": s04, "S08": s08, "S09": s09,
           "N1": n1, "N2": n2, "N3": n3, "N4": n4, "N5": n5, "N6": n6, "N8": n8}
# Longest each may take, seconds (the recorder aborts past it).
MAX_SECONDS = {"S03": 25 * 60, "S04": 50 * 60, "S09": 20 * 60}
DEFAULT_MAX_SECONDS = 15 * 60


def run(scenario_id: str, rec: Recorder) -> None:
    install_scripts()
    started = time.time()
    try:
        RECIPES[scenario_id](rec)
    finally:
        rec.log(recipe_seconds=round(time.time() - started, 1))
