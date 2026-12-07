"""Regression cases for catalogue-review-codex-r1, using synthetic recordings only."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "runner"))

import fixture
import scoring
import sfc


class ScoringRegressions(unittest.TestCase):
    roles = {"target": {"ids": ["short", "session", "name"]},
             "bystander": {"ids": ["other-short", "other-name"]}}

    def loop_score(self, events, truth=None, **extra):
        scenario = {"id": "S09", "expect": {
            "worker": "target", "accept": ["restart_loop"], "from": "loop_eligible",
            "deadline_s": 120,
            "tolerate": [{"states": ["crashed", "restarted"], "from": "kill"}], **extra}}
        if truth is None:
            # Deliberately not chronological: the first occurrence is the earliest timestamp.
            truth = [{"t": 90, "event": "kill"}, {"t": 50, "event": "kill"},
                     {"t": 100, "event": "loop_eligible"}]
        return scoring.score_run(scenario, truth, self.roles, events, (0, 400))

    def test_07_tolerates_constituent_failures_from_first_kill(self):
        events = [{"t": 50, "worker": "short", "state": "crashed"},
                  {"t": 90, "worker": "short", "state": "restarted"},
                  {"t": 110, "worker": "short", "state": "crashed"},
                  {"t": 120, "worker": "short", "state": "restart_loop"}]
        result = self.loop_score(events)
        self.assertEqual(result["false_positives"], [])
        self.assertEqual(result["wrong_alarms"], [])
        self.assertEqual(len(result["tolerated"]), 2)
        self.assertEqual(result["verdict"], "recognized")
        self.assertEqual(result["latency_s"], 20)
        self.assertEqual(result["healthy_s"], 450)

    def test_07_tolerance_does_not_hide_other_states_roles_or_early_alarms(self):
        events = [{"t": 49, "worker": "short", "state": "crashed"},
                  {"t": 60, "worker": "other-short", "state": "restarted"},
                  {"t": 70, "worker": "short", "state": "restart_loop"},
                  {"t": 110, "worker": "short", "state": "gone"},
                  {"t": 120, "worker": "short", "state": "restarted"}]
        result = self.loop_score(events)
        self.assertEqual(result["verdict"], "missed")
        self.assertEqual(len(result["false_positives"]), 3)
        self.assertEqual(len(result["wrong_alarms"]), 1)
        self.assertEqual(len(result["tolerated"]), 1)

    def test_07_healthy_time_ends_at_earlier_boundary(self):
        for kill, expected in ((-10, 400), (50, 450), (150, 500)):
            with self.subTest(kill=kill):
                result = self.loop_score([], [{"t": kill, "event": "kill"},
                                             {"t": 100, "event": "loop_eligible"}])
                self.assertEqual(result["healthy_s"], expected)

    def test_07_s09_declares_kill_tolerance(self):
        scenario = json.loads((REPO / "scenarios/S09-restart-loop/scenario.json").read_text())
        self.assertEqual(scenario["expect"]["tolerate"],
                         [{"states": ["crashed", "restarted"], "from": "kill"}])

    def test_18_control_false_positives_deduplicate_worker_aliases(self):
        events = [{"t": i, "worker": worker, "state": "stopped"}
                  for i, worker in enumerate(("short", "session", "name", "unknown-a", "unknown-b"))]
        result = scoring.score_run({"control": True}, [], self.roles, events, (0, 10))
        self.assertEqual([e["worker"] for e in result["false_positives"]],
                         ["short", "unknown-a", "unknown-b"])

    def test_18_wrong_and_premature_alarms_deduplicate_worker_aliases(self):
        events = [{"t": 10, "worker": "short", "state": "gone"},
                  {"t": 20, "worker": "name", "state": "gone"},
                  {"t": 110, "worker": "short", "state": "gone"},
                  {"t": 120, "worker": "session", "state": "gone"}]
        result = self.loop_score(events)
        self.assertEqual(len(result["false_positives"]), 1)
        self.assertEqual(len(result["wrong_alarms"]), 1)


class RunnerRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="sfc-test-", dir=REPO)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.detector = self.root / "adapters/detectors/toy"
        self.detector.mkdir(parents=True)
        (self.detector / "adapter.json").write_text('{"name": "toy", "version": "1"}')
        self.detect("pass\n")

    def detect(self, code):
        path = self.detector / "detect"
        path.write_text(f"#!{sys.executable}\n" + code)
        path.chmod(0o755)

    def scenario(self, sid="N1", control=True, recording="eval", version="toy", track="ranked"):
        folder = self.root / "scenarios" / sid
        folder.mkdir(parents=True, exist_ok=True)
        spec = {"id": sid, "control": control, "track": track}
        if not control:
            spec["expect"] = {"worker": "target", "accept": ["restarted"],
                              "from": "kill", "deadline_s": 60}
        (folder / "scenario.json").write_text(json.dumps(spec))
        if recording is None:
            return
        dest = folder / "fixtures" / f"claude-code-{version}" / recording
        writer = fixture.Writer(dest)
        writer.frame(0, {})
        writer.frame(10, {})
        if not control:
            writer.truth(5, "kill", worker="target")
        writer.close({"target": {"ids": ["short", "name"]}})
        return dest

    def score(self, only=None, recording="eval"):
        return sfc.score_detector(self.root, "toy", only, recording)

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                code = sfc.main(["--root", str(self.root), *args])
            except SystemExit as exc:
                code = exc.code
        return code, stdout.getvalue(), stderr.getvalue()

    def save_result(self, result, name="toy"):
        dest = self.root / "results" / name
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "1.json").write_text(json.dumps(result))

    def test_10_missing_ranked_scenarios_and_controls_stay_in_denominators(self):
        self.scenario("S1", control=False)
        self.scenario("S2", control=False, recording="dev")
        self.scenario("N1", recording=None)
        result = self.score()
        self.assertEqual(set(result["runs"]), {"S1", "S2", "N1"})
        self.assertEqual(result["runs"]["S2"]["verdict"], "missing")
        self.assertEqual(result["runs"]["N1"]["verdict"], "missing")
        row = result["row"]
        self.assertEqual((row["scenarios"], row["controls"]), (2, 1))
        self.assertEqual((row["missing_scenarios"], row["missing_controls"], row["missing"]),
                         (1, 1, 2))
        self.assertEqual(row["errors"], 0)
        self.assertFalse(row["complete"])
        self.save_result(result)
        board = sfc.board(self.root)
        self.assertIn("| Missing |", board)
        self.assertIn("incomplete: not ranked", board)
        self.assertIn("| S2 | missing |", board)
        self.assertIn("| N1 | missing |", board)
        self.assertIn("| 2 | 0 |", board)

    def test_10_all_missing_still_produces_an_incomplete_row(self):
        self.scenario("S1", control=False, recording=None)
        self.scenario("N1", recording=None)
        result = self.score()
        self.assertIsNotNone(result["row"])
        self.assertEqual(result["row"]["missing"], 2)
        self.assertFalse(result["row"]["complete"])

    def test_10_scenario_filter_cannot_produce_a_complete_subset(self):
        self.scenario("S1", control=False)
        self.scenario("N1")
        self.scenario("C1", recording=None, track="conformance")
        result = self.score(only=["N1"])
        self.assertEqual(result["runs"]["S1"]["verdict"], "missing")
        self.assertFalse(result["row"]["complete"])
        self.assertEqual(result["row"]["scenarios"], 1)
        self.assertNotIn("C1", result["runs"])

    def test_11_dev_requires_an_explicit_destination(self):
        self.scenario(recording="dev")
        code, _, error = self.cli("score", "--detector", "toy", "--recording", "dev")
        self.assertEqual(code, 2)
        self.assertIn("--stdout", error)
        self.assertIn("--out", error)
        self.assertFalse((self.root / "results").exists())

    def test_11_dev_stdout_and_custom_out_preserve_eval_results(self):
        self.scenario()
        self.scenario(recording="dev")
        self.assertEqual(self.cli("score", "--detector", "toy", "--unfrozen")[0], 0)
        path = self.root / "results/toy/1.json"
        before = path.read_bytes()
        code, output, _ = self.cli("score", "--detector", "toy", "--recording", "dev", "--stdout")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["recording"], "dev")
        dest = self.root / "development"
        self.assertEqual(self.cli("score", "--detector", "toy", "--recording", "dev",
                                  "--out", str(dest))[0], 0)
        self.assertEqual(json.loads((dest / "toy/1.json").read_text())["recording"], "dev")
        self.assertEqual(path.read_bytes(), before)
        # An explicit output path must not bypass the prohibition on dev results/ files.
        code, _, _ = self.cli("score", "--detector", "toy", "--recording", "dev",
                              "--out", str(self.root / "results/development"))
        self.assertEqual(code, 2)
        self.assertEqual(path.read_bytes(), before)

    def test_board_columns_tell_two_versions_of_one_detector_apart(self):
        self.scenario()
        result = self.score()
        for version in ("0.5.3", "0.6.0"):
            result["version"] = version
            dest = self.root / "results" / "toy"
            dest.mkdir(parents=True, exist_ok=True)
            (dest / f"{version}.json").write_text(json.dumps(result))
        board = sfc.board(self.root)
        self.assertIn("| Scenario | toy 0.5.3 | toy 0.6.0 |", board)

    def test_11_board_reads_eval_recordings_only(self):
        self.scenario()
        result = self.score()
        for recording in ("dev", None):
            with self.subTest(recording=recording):
                result["recording"] = recording
                result["detector"] = "excluded"
                self.save_result(result, "excluded")
                self.assertNotIn("| excluded", sfc.board(self.root))
        result["recording"], result["detector"] = "eval", "included"
        self.save_result(result, "included")
        self.assertIn("| included |", sfc.board(self.root))

    def test_11_dev_cannot_follow_an_output_symlink_into_results(self):
        self.scenario()
        self.scenario(recording="dev")
        self.assertEqual(self.cli("score", "--detector", "toy", "--unfrozen")[0], 0)
        path = self.root / "results/toy/1.json"
        before = path.read_bytes()
        dest = self.root / "development"
        dest.mkdir()
        (dest / "toy").symlink_to(path.parent, target_is_directory=True)
        code, _, error = self.cli("score", "--detector", "toy", "--recording", "dev",
                                  "--out", str(dest))
        self.assertEqual(code, 2)
        self.assertIn("results/", error)
        self.assertEqual(path.read_bytes(), before)

    def test_12_duplicate_fixture_versions_are_an_explicit_error(self):
        for recording in ("eval", "dev"):
            self.scenario(recording=recording)
            self.scenario(recording=recording, version="other")
            with self.subTest(recording=recording):
                with self.assertRaisesRegex(scoring.InvalidFixture,
                                            rf"N1.*{recording}.*more than one fixture"):
                    self.score(recording=recording)
        code, _, error = self.cli("score", "--detector", "toy", "--stdout")
        self.assertEqual(code, 2)
        self.assertIn("more than one fixture", error)

    def test_13_oversized_stdout_is_an_error_and_tail_is_not_parsed(self):
        self.scenario()
        self.detect("import json, sys\n"
                    "print(json.dumps({'worker': 'short', 'state': 'done'}), flush=True)\n"
                    f"sys.stdout.write(' ' * {sfc.MAX_OUTPUT_BYTES * 4} + '\\n')\n"
                    "print(json.dumps({'worker': 'short', 'state': 'gone'}))\n")
        run = self.score()["runs"]["N1"]
        self.assertEqual(run["errors"], 2)
        self.assertEqual(run["verdict"], "error")
        self.assertEqual([e["error"] for e in run["error_log"]], ["output over 1 MB"] * 2)
        self.assertTrue(all(e["state"] == "done" for e in run["events"]))

    def test_13_capture_is_bounded_and_exact_limit_is_allowed(self):
        dest = self.scenario()
        fx = fixture.load(dest)
        fx.frames = fx.frames[:1]
        for size, errors in ((sfc.MAX_OUTPUT_BYTES, 0), (sfc.MAX_OUTPUT_BYTES * 4, 1)):
            with self.subTest(size=size):
                self.detect(f"import sys\nsys.stdout.write(' ' * {size})\n")
                captured = []
                original = sfc.os.read

                def read(fd, n):
                    data = original(fd, n)
                    captured.append(len(data))
                    return data

                with mock.patch.object(sfc.os, "read", side_effect=read):
                    replayed = sfc.replay(self.detector, fx)
                self.assertLessEqual(sum(captured), sfc.MAX_OUTPUT_BYTES + 1)
                self.assertEqual(len(replayed["errors"]), errors)

    def test_14_non_string_state_and_worker_are_invalid_lines(self):
        for field in ("state", "worker"):
            for value in ([], {}, None, 42, True):
                with self.subTest(field=field, value=value):
                    obj = {"worker": "short", "state": "restarted", field: value}
                    events, invalid = sfc._parse(json.dumps(obj).encode(),
                                                  self.root / "world", self.root / "state")
                    self.assertEqual(events, [])
                    self.assertEqual(invalid, 1)

    def test_14_invalid_fields_become_run_errors(self):
        self.scenario()
        self.detect("print('{\"worker\":\"short\",\"state\":[]}')\n"
                    "print('{\"worker\":{},\"state\":\"done\"}')\n")
        run = self.score()["runs"]["N1"]
        self.assertEqual(run["errors"], 2)
        self.assertEqual(run["verdict"], "error")
        self.assertEqual([e["error"] for e in run["error_log"]], ["2 invalid line(s)"] * 2)

    def test_19_all_temporary_paths_are_normalized_in_text_and_next(self):
        self.scenario()
        self.detect("import json, os\nfrom pathlib import Path\n"
                    "world = Path(os.environ['HOME'])\n"
                    "paths = [str(world), os.environ['SFC_STATE'], os.environ['SFC_SHIM_DATA'],\n"
                    "         os.getcwd(), str(world.parent), os.environ['SFC_PROCS']]\n"
                    "text = ' '.join(paths)\n"
                    "print(json.dumps({'worker': 'short', 'state': 'done', 'text': text, 'next': text}))\n")
        first, second = self.score(), self.score()
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))
        event = first["runs"]["N1"]["events"][0]
        expected = "<world> <state> <shim> <scratch> <run> <shim>/procs.json"
        self.assertEqual(event["text"], expected)
        self.assertEqual(event["next"], expected)

    def test_20_board_prints_healthy_hours_beside_false_positive_rate(self):
        self.scenario()
        result = self.score()
        result["row"].update(false_positives=3, false_positives_per_healthy_hour=1.5,
                             healthy_hours=2.0)
        self.save_result(result)
        board = sfc.board(self.root)
        self.assertIn("False positives (per healthy hour) | Healthy hours |", board)
        self.assertIn("| 3 (1.5) | 2 |", board)


if __name__ == "__main__":
    unittest.main()
