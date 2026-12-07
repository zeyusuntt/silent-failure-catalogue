"""Runner, scoring and shim tests on hand-built toy fixtures. Standard library only:

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "runner"))

import fixture  # noqa: E402
import scoring  # noqa: E402
import sfc  # noqa: E402

T0 = 1_800_000_000.0
SID = "11111111-2222-4333-8444-555555555555"
SHORT = "a1b2c3d4"
TRANSCRIPT = f".claude/projects/-home-sfc-work/{SID}.jsonl"


def agents(state="working", pid=4000001, started=1_799_999_990_000, waiting=None, present=True):
    if not present:
        return b"[]"
    entry = {"id": SHORT, "pid": pid, "kind": "background", "startedAt": started,
             "sessionId": SID, "name": "toy-worker", "status": "busy", "state": state}
    if waiting:
        entry["waitingFor"] = waiting
    return json.dumps([entry]).encode()


class Toy:
    """A catalogue root in a temp folder, with the repo's adapters linked in."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "adapters").symlink_to(REPO / "adapters")

    def scenario(self, sid, spec, frames, truth, recording="eval"):
        sdir = self.root / "scenarios" / sid
        sdir.mkdir(parents=True)
        (sdir / "scenario.json").write_text(json.dumps({"id": sid, **spec}))
        w = fixture.Writer(sdir / "fixtures" / "claude-code-toy" / recording)
        for t, files, cmd in frames:
            w.frame(t, files, {"claude agents --json --all": (cmd, 0)})
        for t, event in truth:
            w.truth(t, event, worker="target")
        w.close({"target": {"ids": [SHORT, SID, "toy-worker"]}})

    def close(self):
        self.tmp.cleanup()


def kill_restart_frames():
    line = b'{"type":"user"}\n'
    frames = []
    for i in range(8):
        t = T0 + 10 * i
        restarted = i >= 4
        frames.append((t, {TRANSCRIPT: (line * (i + 1), t)},
                       agents(pid=4000002 if restarted else 4000001,
                              started=1_800_000_040_000 if restarted else 1_799_999_990_000)))
    return frames


S01 = {"title": "toy kill", "class": "crash", "control": False,
       "expect": {"worker": "target", "accept": ["crashed", "restarted"], "from": "kill",
                  "deadline_s": 60}}
N1 = {"title": "toy healthy", "control": True}


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.toy = Toy()

    def tearDown(self):
        self.toy.close()

    def test_poller_recognizes_a_restart_and_the_state_reader_does_not(self):
        self.toy.scenario("S01", S01, kill_restart_frames(), [(T0 + 35, "kill")])
        poller = sfc.score_detector(self.toy.root, "reference-poller", None, "eval")
        state = sfc.score_detector(self.toy.root, "claude-agents-state", None, "eval")
        self.assertEqual(poller["runs"]["S01"]["verdict"], "recognized")
        self.assertEqual(poller["runs"]["S01"]["latency_s"], 5.0)  # frame at T0+40, kill at T0+35
        self.assertEqual(poller["runs"]["S01"]["resolution_s"], 10.0)
        self.assertEqual(state["runs"]["S01"]["verdict"], "missed")
        self.assertEqual(poller["runs"]["S01"]["errors"], 0)

    def test_a_healthy_control_is_clean_and_a_done_is_not_an_alarm(self):
        frames = [(T0 + 10 * i, {TRANSCRIPT: (b"x\n" * (i + 1), T0 + 10 * i)},
                   agents(state="done" if i >= 3 else "working")) for i in range(5)]
        self.toy.scenario("N1", N1, frames, [])
        result = sfc.score_detector(self.toy.root, "reference-poller", None, "eval")
        self.assertEqual(result["runs"]["N1"]["verdict"], "clean")
        self.assertIn("done", [e["state"] for e in result["runs"]["N1"]["events"]])

    def test_two_runs_are_byte_identical(self):
        self.toy.scenario("S01", S01, kill_restart_frames(), [(T0 + 35, "kill")])
        a = json.dumps(sfc.score_detector(self.toy.root, "reference-poller", None, "eval"),
                       sort_keys=True)
        b = json.dumps(sfc.score_detector(self.toy.root, "reference-poller", None, "eval"),
                       sort_keys=True)
        self.assertEqual(a, b)
        self.assertNotIn(str(self.toy.root), a.replace(str(self.toy.root / "scenarios"), ""))

    def test_silence_threshold_is_judged_on_the_replay_clock(self):
        # The transcript stops growing at T0. Frames at 599 s and 601 s of silence: the poller's
        # 600 s threshold must fall between them, whatever the real clock says.
        frames = [(T0 + d, {TRANSCRIPT: (b"x\n", T0)}, agents()) for d in (0, 599, 601)]
        self.toy.scenario("N1", N1, frames, [])
        run = sfc.score_detector(self.toy.root, "reference-poller", None, "eval")["runs"]["N1"]
        silent = [e for e in run["events"] if e["state"] == "silent_command"]
        self.assertEqual(len(silent), 1)
        self.assertEqual(silent[0]["t"], T0 + 601)
        self.assertEqual(run["verdict"], "false_alarm")  # a control: any alarm counts against it

    def test_a_detector_that_fails_makes_a_control_an_error_not_clean(self):
        bad = self.toy.root / "adapters-bad" / "broken"
        bad.mkdir(parents=True)
        (bad / "detect").write_text("#!/bin/sh\nexit 3\n")
        (bad / "detect").chmod(0o755)
        (bad / "adapter.json").write_text('{"name": "broken", "version": "0"}')
        (self.toy.root / "adapters").unlink()
        (self.toy.root / "adapters").mkdir()
        (self.toy.root / "adapters" / "detectors").symlink_to(self.toy.root / "adapters-bad")
        frames = [(T0 + 10 * i, {}, agents()) for i in range(3)]
        self.toy.scenario("N1", N1, frames, [])
        run = sfc.score_detector(self.toy.root, "broken", None, "eval")["runs"]["N1"]
        self.assertEqual(run["verdict"], "error")
        self.assertEqual(run["errors"], 3)


class ScoringTests(unittest.TestCase):
    roles = {"target": {"ids": ["w1"]}, "bystander": {"ids": ["w2"]}}
    truth = [{"t": 100.0, "event": "kill"}]
    span = (0.0, 400.0)

    def score(self, events, **expect):
        scenario = {"id": "X", "expect": {"worker": "target", "accept": ["restarted"],
                                          "from": "kill", "deadline_s": 60, **expect}}
        return scoring.score_run(scenario, self.truth, self.roles, events, self.span)

    def test_a_premature_alarm_on_the_target_is_a_false_positive(self):
        r = self.score([{"t": 50.0, "worker": "w1", "state": "restarted"}])
        self.assertEqual(r["verdict"], "missed")
        self.assertEqual(len(r["false_positives"]), 1)

    def test_a_wrong_alarm_counts_even_when_the_right_one_also_came(self):
        r = self.score([{"t": 110.0, "worker": "w1", "state": "gone"},
                        {"t": 120.0, "worker": "w1", "state": "restarted"}])
        self.assertEqual(r["verdict"], "recognized")
        self.assertEqual(len(r["wrong_alarms"]), 1)

    def test_an_alarm_after_the_deadline_is_late(self):
        r = self.score([{"t": 200.0, "worker": "w1", "state": "restarted"}])
        self.assertEqual(r["verdict"], "late")
        self.assertEqual(r["latency_s"], 100.0)

    def test_grace_moves_the_window_open(self):
        r = self.score([{"t": 120.0, "worker": "w1", "state": "restarted"}], grace_s=30)
        self.assertEqual(r["verdict"], "missed")
        self.assertEqual(len(r["false_positives"]), 1)

    def test_bystander_alarms_and_repeats_count_once_per_worker_and_state(self):
        r = self.score([{"t": 10.0 * i, "worker": "w2", "state": "stopped"} for i in range(5)])
        self.assertEqual(len(r["false_positives"]), 1)

    def test_healthy_time_excludes_the_target_after_its_window_opens(self):
        r = self.score([])
        self.assertEqual(r["healthy_s"], 100.0 + 400.0)

    def test_missing_effect_event_is_an_invalid_fixture(self):
        scenario = {"id": "X", "expect": {"worker": "target", "accept": ["restarted"],
                                          "from": "kill", "deadline_s": 60}}
        with self.assertRaises(scoring.InvalidFixture):
            scoring.score_run(scenario, [], self.roles, [], self.span)

    def test_two_roles_may_be_accepted(self):
        scenario = {"id": "S08", "expect": {"from": "kill", "deadline_s": 60, "accept": [
            {"worker": "target", "states": ["supervisor_down"]},
            {"worker": "bystander", "states": ["crashed"]}]}}
        r = scoring.score_run(scenario, self.truth, self.roles,
                              [{"t": 130.0, "worker": "w2", "state": "crashed"}], self.span)
        self.assertEqual(r["verdict"], "recognized")


class ShimTests(unittest.TestCase):
    def run_py(self, code, procs=None):
        env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO / "runner" / "clockshim"),
               "SFC_NOW": "1800000000.5", "TZ": "UTC"}
        with tempfile.TemporaryDirectory() as d:
            if procs is not None:
                Path(d, "procs.json").write_text(json.dumps({"alive": procs}))
                env["SFC_PROCS"] = str(Path(d, "procs.json"))
            out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                                 text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_clocks_read_the_frame_and_stay_fixed_through_a_sleep(self):
        out = self.run_py("import time, datetime\n"
                          "a = time.monotonic(); time.sleep(3600); b = time.monotonic()\n"
                          "print(time.time(), b - a, datetime.datetime.now().isoformat())")
        self.assertEqual(out, "1800000000.5 0.0 2027-01-15T08:00:00.500000")

    def test_a_detector_that_waits_for_time_to_pass_errors_instead_of_hanging(self):
        # A loop on the wall clock never ends under a fixed clock; the runner's call limit ends it.
        code = "import time\nend = time.time() + 1\nwhile time.time() < end:\n    time.sleep(0.1)\n"
        env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO / "runner" / "clockshim"),
               "SFC_NOW": "1800000000.5"}
        with self.assertRaises(subprocess.TimeoutExpired):
            subprocess.run([sys.executable, "-c", code], env=env, timeout=2)

    def test_process_table_answers_signal_zero_and_refuses_real_signals(self):
        out = self.run_py("import os\n"
                          "os.kill(4000001, 0)\n"
                          "try:\n    os.kill(4000002, 0)\nexcept ProcessLookupError:\n    print('dead')\n"
                          "try:\n    os.kill(4000001, 9)\nexcept PermissionError:\n    print('refused')",
                          procs=[4000001])
        self.assertEqual(out.split(), ["dead", "refused"])

    def test_the_claude_shim_answers_only_recorded_commands(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "commands.json").write_text(json.dumps(
                {"claude agents --json --all": {"stdout": "[]", "exit": 0}}))
            env = {"PATH": "/usr/bin:/bin", "SFC_SHIM_DATA": d}
            shim = str(REPO / "runner" / "shim" / "claude")
            ok = subprocess.run([shim, "agents", "--json", "--all"], env=env, capture_output=True,
                                text=True)
            no = subprocess.run([shim, "stop", SHORT], env=env, capture_output=True, text=True)
        self.assertEqual((ok.returncode, ok.stdout), (0, "[]"))
        self.assertEqual(no.returncode, 127)


class FixtureTests(unittest.TestCase):
    def test_a_path_outside_the_world_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            w = fixture.Writer(Path(d))
            for bad in ("../x", "/etc/passwd", "a//b", "a/./b"):
                with self.assertRaises(ValueError):
                    w.frame(1.0, {bad: (b"", 1.0)})


if __name__ == "__main__":
    unittest.main()
