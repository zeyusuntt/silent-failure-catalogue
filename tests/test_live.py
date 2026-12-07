"""Recorder regressions using synthetic files and mocked process operations only."""

from __future__ import annotations

import json
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "runner"))

import live
import recipes
import sfc

REAL_LISTING = live.listing


class RecorderTestCase(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=REPO)))
        self.home = self.tmp / "home"
        self.workspace = self.tmp / "work"
        self.stack.enter_context(patch.object(live, "CLAUDE_HOME", self.home))
        self.stack.enter_context(patch.object(live, "WORKSPACE", self.workspace))
        self.run = self.stack.enter_context(patch.object(
            live, "_run", side_effect=AssertionError("unmocked process operation")))
        self.listing = self.stack.enter_context(patch.object(live, "listing", return_value=[]))
        self.proc_start = self.stack.enter_context(patch.object(
            live, "proc_start", return_value="original start"))
        self.proc_command = self.stack.enter_context(patch.object(
            live, "proc_command", return_value="claude bg-spare"))
        self.kill = self.stack.enter_context(patch.object(live.os, "kill"))
        self.rec = live.Recorder("S03", self.tmp / "raw", 1000)
        self.addCleanup(self.rec.truth_file.close)
        self.addCleanup(self.rec.log_file.close)
        self.rec.expect("target")
        self.rec.ledger["target"].update(id="target-id", session="target-session", mode="default")
        self.settings = self.rec.settings_file("target", [], "default")
        self.flags = ["--setting-sources", "local", "--permission-mode", "default",
                      "--settings", str(self.settings)]
        self.write_job()

    def write_job(self, role="target", **fields):
        path = self.home / "jobs" / self.rec.ledger[role]["id"] / "state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"state": "working", "respawnFlags": self.flags, **fields}
        path.write_text(json.dumps(data))
        return path

    def entry(self, role="target", **fields):
        led = self.rec.ledger[role]
        return {"id": led["id"], "sessionId": led["session"], "name": led["name"],
                "cwd": str(self.workspace), "state": "working", "pid": 4000001,
                "startedAt": 1000, **fields}


class SafetyFlagsTests(RecorderTestCase):
    def test_missing_settings_flag_is_rejected(self):
        self.write_job(respawnFlags=self.flags[:-2])
        with self.assertRaises(live.Abort):
            self.rec._check_flags("target")

    def test_flag_values_must_immediately_follow_their_options(self):
        for flags in (["--setting-sources", "user", "local", "--permission-mode", "default"],
                      ["--setting-sources", "local", "--permission-mode", "dontAsk", "default"]):
            with self.subTest(flags=flags):
                self.write_job(respawnFlags=[*flags, "--settings", str(self.settings)])
                with self.assertRaises(live.Abort):
                    self.rec._check_flags("target")

    def test_settings_must_be_readable_json_with_all_safety_values_false(self):
        bad_settings = ["invalid json", "[]"]
        for key in live.SAFE_SETTINGS:
            bad_settings.extend(json.dumps(data) for data in (
                {**live.SAFE_SETTINGS, key: True},
                {k: v for k, v in live.SAFE_SETTINGS.items() if k != key},
                {**live.SAFE_SETTINGS, key: 0}))
        for data in bad_settings:
            with self.subTest(data=data):
                self.settings.write_text(data)
                with self.assertRaises(live.Abort):
                    self.rec._check_flags("target")
        self.settings.unlink()
        with self.assertRaises(live.Abort):
            self.rec._check_flags("target")

    def test_safe_settings_and_no_bridge_are_accepted(self):
        self.write_job(bridgeSessionId=None)
        self.rec._check_flags("target")
        self.write_job(bridgeSessionId="remote-bridge")
        with self.assertRaises(live.Abort):
            self.rec._check_flags("target")

    def test_missing_job_aborts_on_third_frame_after_resolution(self):
        (self.home / "jobs" / "target-id" / "state.json").unlink()
        self.listing.return_value = [self.entry()]
        self.rec.resolve("target")
        self.rec.frame()
        self.rec.frame()
        with self.assertRaises(live.Abort):
            self.rec.frame()


class KillIdentityTests(RecorderTestCase):
    def setUp(self):
        super().setUp()
        self.listing.return_value = [self.entry()]
        self.run.side_effect = None
        self.run.return_value = subprocess.CompletedProcess([], 0, "5000001", "")
        self.session_file = self.home / "sessions" / "4000001.json"
        self.session_file.parent.mkdir(parents=True)
        self.session_file.write_text(json.dumps({"sessionId": "target-session"}))

    def test_stale_target_listing_cannot_authorize_a_bystanders_pid(self):
        self.session_file.write_text(json.dumps({"sessionId": "bystander-session"}))
        with self.assertRaises(live.Abort):
            self.rec.kill("target")
        self.assertEqual(self.rec.frames, 1)
        self.kill.assert_not_called()

    def test_missing_process_session_file_refuses_kill(self):
        self.session_file.unlink()
        with self.assertRaises(live.Abort):
            self.rec.kill("target")
        self.kill.assert_not_called()

    def test_missing_ledger_session_cannot_establish_ownership(self):
        self.rec.ledger["target"]["session"] = None
        self.session_file.write_text('{"sessionId": null}')
        with self.assertRaises(live.Abort):
            self.rec.kill("target")
        self.kill.assert_not_called()

    def test_nonregular_process_session_file_refuses_kill(self):
        self.session_file.unlink()
        self.session_file.mkdir()
        with self.assertRaises(live.Abort):
            self.rec.kill("target")
        self.kill.assert_not_called()

    def test_malformed_process_session_identity_refuses_kill(self):
        for content in ("bad JSON", "[]", "null", "{}", '{"sessionId": null}'):
            with self.subTest(content=content):
                self.session_file.write_text(content)
                with self.assertRaises(live.Abort):
                    self.rec.kill("target")
                self.kill.assert_not_called()

    def test_unseen_pid_requires_a_coherent_frame_before_kill(self):
        with patch.object(self.rec, "frame", wraps=self.rec.frame) as frame:
            self.rec.kill("target")
        frame.assert_called_once_with()
        self.assertEqual(self.rec.frames, 1)
        self.kill.assert_called_once_with(4000001, live.signal.SIGKILL)

    def test_unseen_pid_is_not_trusted_when_frame_does_not_note_it(self):
        with patch.object(self.rec, "frame") as frame:
            with self.assertRaises(live.Abort):
                self.rec.kill("target")
        frame.assert_called_once_with()
        self.assertEqual(self.rec.ledger["target"]["pids"], {})
        self.kill.assert_not_called()

    def test_listing_must_still_name_the_pid_after_the_new_frame(self):
        def capture():
            self.rec._note_pids([self.entry()])
            self.listing.return_value = [self.entry(pid=4000002)]

        with patch.object(self.rec, "frame", side_effect=capture):
            with self.assertRaises(live.Abort):
                self.rec.kill("target")
        self.kill.assert_not_called()

    def test_pid_reuse_after_the_frame_aborts(self):
        self.proc_start.side_effect = ["original start", "reused start"]
        with self.assertRaises(live.Abort):
            self.rec.kill("target")
        self.kill.assert_not_called()

    def test_previously_noted_pid_can_be_killed_without_an_extra_frame(self):
        self.rec._note_pids([self.entry()])
        with patch.object(self.rec, "frame") as frame:
            self.rec.kill("target")
        frame.assert_not_called()
        self.kill.assert_called_once_with(4000001, live.signal.SIGKILL)


class ListingAndCleanupTests(RecorderTestCase):
    def test_listing_distinguishes_failures_from_an_empty_list(self):
        self.run.side_effect = None
        for code, output in ((1, "[]"), (0, "{}"), (0, "null"), (0, "bad JSON")):
            with self.subTest(code=code, output=output):
                self.run.return_value = subprocess.CompletedProcess([], code, output, "")
                self.assertIsNone(REAL_LISTING())
        for error in (OSError("failed"), subprocess.TimeoutExpired("listing", 30)):
            self.run.side_effect = error
            self.assertIsNone(REAL_LISTING())
        self.run.side_effect = None
        self.run.return_value = subprocess.CompletedProcess([], 0, "[]", "")
        self.assertEqual(REAL_LISTING(), [])

    def test_entry_and_resolve_abort_when_listing_is_unavailable(self):
        self.listing.return_value = None
        for call in (lambda: self.rec.entry("target"), lambda: self.rec.resolve("target")):
            with self.subTest(call=call):
                with self.assertRaises(live.Abort):
                    call()

    def test_failed_listing_never_produces_a_frame(self):
        self.listing.return_value = None
        self.rec.frame()
        self.assertEqual(self.rec.frames, 0)

    def test_cleanup_attempts_both_verbs_for_every_role_despite_errors(self):
        self.rec.expect("supervisor")
        self.rec.ledger["supervisor"]["id"] = "supervisor-id"
        self.run.side_effect = [subprocess.TimeoutExpired("stop", 60), OSError("rm failed"),
                                subprocess.CompletedProcess([], 1, "", "stop failed"),
                                subprocess.CompletedProcess([], 0, "", "")]
        self.assertEqual(self.rec.cleanup(), [])
        self.assertEqual([call.args[0] for call in self.run.call_args_list], [
            ["claude", "stop", "target-id"], ["claude", "rm", "target-id"],
            ["claude", "stop", "supervisor-id"], ["claude", "rm", "supervisor-id"]])
        log = (self.rec.raw / "recorder.log").read_text()
        self.assertIn("rm failed", log)
        self.assertIn("stop failed", log)

    def test_cleanup_reports_all_sessions_unverified_after_three_failed_listings(self):
        self.rec.expect("unresolved")
        self.listing.return_value = None
        self.run.side_effect = None
        self.run.return_value = subprocess.CompletedProcess([], 1, "", "failed")
        self.assertEqual(set(self.rec.cleanup()),
                         {led["name"] for led in self.rec.ledger.values()})
        # One resolution attempt for the unresolved role, then three verification attempts.
        self.assertEqual(self.listing.call_count, 4)

    def test_cleanup_retries_verification_and_reports_a_session_still_listed_by_id(self):
        self.listing.side_effect = [None, None, [self.entry(name="changed-name")]]
        self.run.side_effect = None
        self.run.return_value = subprocess.CompletedProcess([], 0, "", "")
        self.assertEqual(self.rec.cleanup(), [self.rec.ledger["target"]["name"]])
        self.assertEqual(self.listing.call_count, 3)

    def test_record_preflight_handles_an_unavailable_listing(self):
        self.listing.return_value = None
        with patch.object(sfc, "load_scenarios", return_value={"S03": {}}), \
                patch.object(live, "load_ok", return_value=(True, "ok")), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(sfc.record(self.tmp, "S03", "dev", 1), 3)
        self.run.assert_not_called()


class RemovalTests(RecorderTestCase):
    def setUp(self):
        super().setUp()
        self.run.side_effect = None
        self.run.return_value = subprocess.CompletedProcess([], 0, "removed target-id", "")

    def test_successful_removal_allows_multiple_frames_without_job_or_listing(self):
        self.rec.remove("target")
        (self.home / "jobs" / "target-id" / "state.json").unlink()
        for _ in range(5):
            self.assertIsNotNone(self.rec.frame())
        self.assertEqual(self.rec.frames, 5)
        self.assertTrue(self.rec.ledger["target"].get("removed"))
        events = [json.loads(line) for line in
                  (self.rec.raw / "truth.jsonl").read_text().splitlines()]
        self.assertEqual([event["event"] for event in events], ["rm"])

    def test_removed_role_does_not_require_listing_for_a_leftover_working_job(self):
        self.rec.remove("target")
        self.assertIsNotNone(self.rec.frame())
        self.assertEqual(self.rec.frames, 1)

    def test_failed_removal_does_not_mark_removed_or_log_success(self):
        self.run.return_value = subprocess.CompletedProcess([], 1, "", "removal failed")
        with self.assertRaises(live.Abort):
            self.rec.remove("target")
        self.assertFalse(self.rec.ledger["target"].get("removed", False))
        self.assertEqual((self.rec.raw / "truth.jsonl").read_text(), "")
        (self.home / "jobs" / "target-id" / "state.json").unlink()
        self.rec.frame()
        self.rec.frame()
        with self.assertRaises(live.Abort):
            self.rec.frame()

    def test_removal_exception_does_not_mark_removed(self):
        self.run.side_effect = subprocess.TimeoutExpired("rm", 60)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.rec.remove("target")
        self.assertFalse(self.rec.ledger["target"].get("removed", False))
        self.assertEqual((self.rec.raw / "truth.jsonl").read_text(), "")

    def test_removed_target_does_not_exempt_an_unremoved_role_from_missing_job_guard(self):
        self.rec.remove("target")
        self.rec.expect("bystander")
        self.rec.ledger["bystander"].update(id="bystander-id", session="bystander-session")
        self.rec.frame()
        self.rec.frame()
        with self.assertRaises(live.Abort):
            self.rec.frame()


class FrameCoherenceTests(RecorderTestCase):
    def capture(self, before, plain, after):
        self.listing.side_effect = [before, plain, after] * 3
        self.rec.frame()

    def test_plain_listing_must_agree_on_every_identity_field(self):
        for field, value in (("id", "different-id"), ("pid", 4000002),
                             ("startedAt", 2000), ("state", "stopped")):
            with self.subTest(field=field):
                self.capture([self.entry()], [self.entry(**{field: value})], [self.entry()])
                self.assertEqual(self.rec.frames, 0)
                self.assertEqual(self.rec.ledger["target"]["pids"], {})

    def test_all_listings_must_agree_on_every_identity_field(self):
        for field, value in (("id", "different-id"), ("pid", 4000002),
                             ("startedAt", 2000), ("state", "stopped")):
            with self.subTest(field=field):
                self.capture([self.entry()], [self.entry()], [self.entry(**{field: value})])
                self.assertEqual(self.rec.frames, 0)

    def test_crashed_job_with_a_live_listing_pid_is_incoherent(self):
        # On 2.1.318 the listing drops a crashed session's pid until the daemon respawns it.
        self.write_job(state="crashed")
        self.capture([self.entry()], [self.entry()], [self.entry()])
        self.assertEqual(self.rec.frames, 0)
        self.assertEqual(self.rec.ledger["target"]["pids"], {})

    def test_stopped_job_with_a_live_listing_pid_is_incoherent(self):
        # Round 3, finding 1.9: the reviewer's exact reproduction. No recorded frame has a
        # stopped job with a pid (2,250 frames of 2026-12-04).
        self.write_job(state="stopped")
        self.capture([self.entry()], [self.entry()], [self.entry()])
        self.assertEqual(self.rec.frames, 0)

    def test_finished_job_beside_an_active_listing_is_incoherent(self):
        # Recorded frames pair a done job only with a done listing, a stopped job only with a
        # stopped one; an active listing next to either is a stale read.
        for job_state in ("done", "stopped"):
            for listed in ("working", "blocked"):
                with self.subTest(job=job_state, listing=listed):
                    self.write_job(state=job_state)
                    entry = self.entry(state=listed, pid=None)
                    self.capture([entry], [entry], [entry])
                    self.assertEqual(self.rec.frames, 0)

    def test_done_job_with_its_idle_process_is_coherent(self):
        # A session that finished its turn keeps its idle process: job and listing both read
        # done, with a pid (catalogue review round 2, new finding 3; seen in N1 eval frame 2).
        self.write_job(state="done")
        self.capture([self.entry(state="done")], [self.entry(state="done")],
                     [self.entry(state="done")])
        self.assertEqual(self.rec.frames, 1)

    def test_working_job_with_no_listing_entry_is_incoherent(self):
        self.capture([], [], [])
        self.assertEqual(self.rec.frames, 0)

    def test_plain_listing_cannot_add_a_session_absent_from_all_listing(self):
        self.write_job(state="stopped")
        self.capture([], [self.entry(pid=None, state="stopped")], [])
        self.assertEqual(self.rec.frames, 0)

    def test_plain_listing_may_omit_sessions_and_compatible_frames_are_kept(self):
        self.capture([self.entry()], [], [self.entry()])
        self.assertEqual(self.rec.frames, 1)
        meta = json.loads((self.rec.raw / "frames" / "00000" / "frame.json").read_text())
        self.assertEqual(json.loads(meta["commands"]["claude agents --json"]), [])
        self.assertEqual(self.rec.ledger["target"]["pids"], {4000001: "original start"})

    def test_terminal_job_without_a_live_listing_pid_is_compatible(self):
        for state in ("crashed", "stopped", "done"):
            with self.subTest(state=state):
                self.write_job(state=state)
                old_frames = self.rec.frames
                self.capture([self.entry(pid=None, state=state)], [],
                             [self.entry(pid=None, state=state)])
                self.assertEqual(self.rec.frames, old_frames + 1)


class SnapshotPredicateTests(RecorderTestCase):
    def setUp(self):
        super().setUp()
        self.listed = self.entry(waitingFor=None, metadata={"phase": "captured"})
        self.listing.return_value = [self.listed]
        self.write_job(needs=None, metadata={"phase": "captured"})

    def transition_to_prompt(self):
        self.listed["waitingFor"] = "permission"
        self.listed["metadata"]["phase"] = "live"
        self.write_job(needs="approve Bash", metadata={"phase": "live"})

    def wait_after_transition(self, predicate):
        capture = self.rec.frame
        with patch.object(live.time, "time", return_value=100.0) as clock, \
                patch.object(live.time, "sleep", side_effect=lambda _: setattr(clock, "return_value", 120.0)):
            def frame():
                start = capture()
                self.transition_to_prompt()
                clock.return_value = 102.0
                return start

            with patch.object(self.rec, "frame", side_effect=frame):
                return self.rec.wait(predicate, 10)

    def test_prompt_after_capture_cannot_satisfy_wait(self):
        self.assertFalse(self.wait_after_transition(recipes.prompt_open("target")))
        self.assertIsNone(self.rec.wait_capture_start)
        self.assertEqual(self.rec.entry("target")["waitingFor"], "permission")
        self.assertEqual(self.rec.job_state("target")["needs"], "approve Bash")

    def test_snapshot_objects_and_copied_jobs_do_not_drift(self):
        def predicate(rec):
            self.assertEqual(rec.entry("target")["metadata"], {"phase": "captured"})
            self.assertEqual(rec.job_state("target")["metadata"], {"phase": "captured"})
            rec.entry("target")["metadata"]["phase"] = "changed by predicate"
            rec.job_state("target")["metadata"]["phase"] = "changed by predicate"
            self.assertEqual(rec.entry("target")["metadata"], {"phase": "captured"})
            self.assertEqual(rec.job_state("target")["metadata"], {"phase": "captured"})
            return True

        self.assertTrue(self.wait_after_transition(predicate))
        self.assertEqual(self.rec.wait_capture_start, 100.0)
        self.assertEqual(self.listing.call_count, 3)
        self.assertEqual(self.rec.entry("target")["metadata"], {"phase": "live"})
        self.assertEqual(self.rec.job_state("target")["metadata"], {"phase": "live"})

    def test_predicate_exception_restores_live_reads(self):
        def predicate(rec):
            self.assertIsNone(rec.entry("target")["waitingFor"])
            self.assertIsNone(rec.job_state("target")["needs"])
            raise RuntimeError("predicate failed")

        with self.assertRaisesRegex(RuntimeError, "predicate failed"):
            self.wait_after_transition(predicate)
        self.assertIsNone(self.rec.wait_capture_start)
        self.assertEqual(self.rec.entry("target")["waitingFor"], "permission")
        self.assertEqual(self.rec.job_state("target")["needs"], "approve Bash")

    def test_snapshot_uses_copied_jobs_and_freezes_them_before_predicate(self):
        copy_files = self.rec._copy_files
        transition = self.transition_to_prompt

        def copy_then_change_live_job(dest):
            copy_files(dest)
            self.write_job(metadata={"phase": "changed during capture"})

        def change_copied_job():
            transition()
            path = self.rec.raw / "frames" / "00000" / "files" / ".claude" / "jobs" / "target-id" / "state.json"
            path.write_text(json.dumps({"state": "working", "needs": "approve Bash"}))

        def predicate(rec):
            self.assertEqual(rec.job_state("target")["metadata"], {"phase": "captured"})
            return not recipes.prompt_open("target")(rec)

        with patch.object(self.rec, "_copy_files", side_effect=copy_then_change_live_job), \
                patch.object(self, "transition_to_prompt", side_effect=change_copied_job):
            self.assertTrue(self.wait_after_transition(predicate))

    def test_absent_saved_entry_and_job_do_not_fall_back_to_live_reads(self):
        self.rec.ledger["target"]["removed"] = True
        self.listing.return_value = []
        (self.home / "jobs" / "target-id" / "state.json").unlink()

        def predicate(rec):
            self.assertIsNone(rec.entry("target"))
            self.assertIsNone(rec.job_state("target"))
            return True

        def transition():
            self.listing.return_value = [self.listed]
            self.write_job(needs="approve Bash")

        with patch.object(self, "transition_to_prompt", side_effect=transition):
            self.assertTrue(self.wait_after_transition(predicate))
        self.assertIsNotNone(self.rec.entry("target"))
        self.assertEqual(self.rec.job_state("target")["needs"], "approve Bash")


class CaptureTimeTests(RecorderTestCase):
    def test_wait_remembers_the_matching_frames_capture_start(self):
        self.listing.return_value = [self.entry()]
        with patch.object(live.time, "time", return_value=100.0) as clock, \
                patch.object(live.time, "sleep"):
            def predicate(rec):
                matched = rec.frames == 2
                clock.return_value = 120.0 if matched else 101.0
                return matched

            self.assertTrue(self.rec.wait(predicate, 30))
        self.assertEqual(self.rec.wait_capture_start, 101.0)

    def test_dropped_frames_cannot_satisfy_wait_and_clear_old_match_time(self):
        self.rec.wait_capture_start = 50.0
        predicate = Mock(return_value=True)
        with patch.object(live.time, "time", return_value=100.0) as clock, \
                patch.object(live.time, "sleep"):
            def drop():
                clock.return_value = 120.0
                return None

            with patch.object(self.rec, "frame", side_effect=drop):
                self.assertFalse(self.rec.wait(predicate, 10))
        predicate.assert_not_called()
        self.assertIsNone(self.rec.wait_capture_start)

    def test_truth_accepts_an_explicit_timestamp_and_defaults_to_current_time(self):
        with patch.object(live.time, "time", return_value=120.0):
            self.assertEqual(self.rec.truth("prompt_open", "target", t=100.0), 100.0)
            self.assertEqual(self.rec.truth("later", "target"), 120.0)
        events = [json.loads(line) for line in (self.rec.raw / "truth.jsonl").read_text().splitlines()]
        self.assertEqual([event["t"] for event in events], [100.0, 120.0])

    def test_explicit_observed_effect_times_are_marked_anchored(self):
        for event in ("prompt_open", "hang_start", "loop_eligible"):
            self.rec.truth(event, "target", t=100.0)
        events = [json.loads(line) for line in
                  (self.rec.raw / "truth.jsonl").read_text().splitlines()]
        self.assertEqual([event["t"] for event in events], [100.0, 100.0, 100.0])
        for event in events:
            self.assertIs(event.get("anchored"), True)

    def test_default_observation_and_other_explicit_truth_keep_ordinary_behavior(self):
        with patch.object(live.time, "time", return_value=120.0):
            for event in ("prompt_open", "hang_start", "loop_eligible"):
                self.rec.truth(event, "target")
            self.rec.truth("kill", "target", t=100.0, pid_seen=True)
        events = [json.loads(line) for line in
                  (self.rec.raw / "truth.jsonl").read_text().splitlines()]
        self.assertEqual([event["t"] for event in events], [120.0, 120.0, 120.0, 100.0])
        self.assertTrue(all("anchored" not in event for event in events))
        self.assertIs(events[-1]["pid_seen"], True)

    def test_recipes_timestamp_effects_at_the_matching_frame_start(self):
        for recipe, event in ((recipes.s03, "prompt_open"), (recipes.s04, "hang_start"),
                              (recipes.s09, "loop_eligible")):
            with self.subTest(recipe=recipe.__name__):
                rec = Mock()
                rec.launch_argv.return_value = ["synthetic-launch"]
                rec.entry.return_value = {"pid": 4000001}
                times = {}

                def wait(predicate, timeout, step=2, what=""):
                    rec.wait_capture_start = 100.0 + len(times)
                    times[what] = rec.wait_capture_start
                    return True

                rec.wait.side_effect = wait
                with patch.object(recipes, "via_supervisor"):
                    recipe(rec)
                trigger = {"prompt_open": "prompt open", "hang_start": "hang started",
                           "loop_eligible": "restart 3"}[event]
                calls = [call for call in rec.truth.call_args_list if call.args[0] == event]
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0].kwargs.get("t"), times[trigger])


class HungCommandTests(RecorderTestCase):
    def setUp(self):
        super().setUp()
        self.listing.return_value = [self.entry()]
        self.transcript = self.home / "projects" / "synthetic-project" / "target-session.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.pending = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "id": "hang-1",
             "input": {"command": "sh hang.sh"}}]}}
        self.result = {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "hang-1", "content": "finished"}]}}
        self.write_transcript(self.pending)

    def write_transcript(self, *events):
        self.transcript.write_text("".join(json.dumps(event) + "\n" for event in events))

    def still_hung_logged(self):
        self.rec.wait_capture_start = 100.0
        with patch.object(recipes, "via_supervisor"), \
                patch.object(self.rec, "wait", return_value=True), \
                patch.object(self.rec, "observe"), patch.object(self.rec, "truth") as truth:
            recipes.s04(self.rec)
        return any(call.args[0] == "still_hung" for call in truth.call_args_list)

    def test_s04_rejects_nonworking_or_missing_jobs(self):
        for state in ("crashed", "stopped", "done", "blocked"):
            with self.subTest(state=state):
                self.write_job(state=state)
                self.assertFalse(self.still_hung_logged())
        (self.home / "jobs" / "target-id" / "state.json").unlink()
        self.assertFalse(self.still_hung_logged())

    def test_s04_requires_a_live_pid_in_the_targets_listing_entry(self):
        for pid in (None, 0, 1, True):
            with self.subTest(pid=pid):
                self.listing.return_value = [self.entry(pid=pid)]
                self.assertFalse(self.still_hung_logged())
        self.listing.return_value = []
        self.assertFalse(self.still_hung_logged())

    def test_s04_rejects_a_completed_bash_call(self):
        self.write_transcript(self.pending, self.result)
        self.assertFalse(self.still_hung_logged())

    def backgrounded(self, task="bg1"):
        # The exact text Claude Code 2.1.318 returned in both S04 recordings of 2026-12-04.
        return {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "hang-1",
             "content": "Command did not complete within its 120s timeout and was moved to the "
                        f"background (ID: {task}). Output is being written to: /tmp/x.output"}]}}

    def running_task(self):
        self.write_job(state="working", inFlight={"tasks": 1, "queued": 0, "kinds": ["local_bash"]})

    def test_s04_accepts_a_hang_moved_to_the_background_that_still_runs(self):
        self.running_task()
        self.write_transcript(self.pending, self.backgrounded())
        self.assertTrue(self.still_hung_logged())
        # The model's own reply repeats the task id (both recordings); that is not a completion.
        said = {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "It moved to the background as task `bg1`; waiting."}]}}
        self.write_transcript(self.pending, self.backgrounded(), said)
        self.assertTrue(self.still_hung_logged())

    def test_s04_rejects_a_backgrounded_hang_once_its_task_is_reported_or_gone(self):
        notice = {"type": "user", "message": {"content":
            "<task-notification><task-id>bg1</task-id><status>completed</status></task-notification>"}}
        self.running_task()
        self.write_transcript(self.pending, self.backgrounded(), notice)
        self.assertFalse(self.still_hung_logged())
        self.write_transcript(self.pending, self.backgrounded())
        self.write_job(state="working", inFlight={"tasks": 0, "queued": 0, "kinds": []})
        self.assertFalse(self.still_hung_logged())

    def test_s04_rejects_a_finished_hang_beside_another_background_task(self):
        # Round 3, finding 1.8: an unrelated pending Bash call must not stand in for the hang.
        quiet = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "id": "quiet-2",
             "input": {"command": "sh quiet-build.sh"}}]}}
        self.running_task()
        self.write_transcript(self.pending, self.result, quiet)
        self.assertFalse(self.still_hung_logged())
        self.write_transcript(self.pending, self.backgrounded(), quiet)
        self.assertFalse(self.still_hung_logged())
        self.write_transcript(self.pending, self.result)
        self.assertFalse(self.still_hung_logged())

    def test_s04_requires_a_readable_transcript_with_the_hang_command(self):
        for content in ("", "invalid json", json.dumps({"type": "assistant"}),
                        json.dumps({"message": {"content": [{"type": "tool_use", "name": "Bash",
                            "id": "other", "input": {"command": "sh other.sh"}}]}})):
            with self.subTest(content=content):
                self.transcript.write_text(content)
                self.assertFalse(self.still_hung_logged())
        self.transcript.unlink()
        self.assertFalse(self.still_hung_logged())

    def test_s04_accepts_a_pending_hang_and_ignores_other_tool_results(self):
        other_result = {"message": {"content": [
            {"type": "tool_result", "tool_use_id": "other"}]}}
        self.write_transcript(self.pending, other_result)
        self.assertTrue(self.still_hung_logged())

    def test_s04_uses_the_last_matching_bash_call(self):
        second = {"message": {"content": [{"type": "tool_use", "name": "Bash", "id": "hang-2",
                                          "input": {"command": "sh hang.sh"}}]}}
        self.write_transcript(self.pending, self.result, second)
        self.assertTrue(self.still_hung_logged())
        second_result = {"message": {"content": [
            {"type": "tool_result", "tool_use_id": "hang-2"}]}}
        self.write_transcript(self.pending, second, second_result)
        self.assertFalse(self.still_hung_logged())


if __name__ == "__main__":
    unittest.main()
