"""0.2 Claude controls: synthetic files and mocks only, with no live agents or sockets."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "runner"))
import ci_checks
import fixture
import live
import recipes
import redact
import sfc


def jsonl(*rows):
    return b"".join(json.dumps(row).encode() + b"\n" for row in rows)


class SubagentCopyTests(unittest.TestCase):
    def test_subagents_copy_only_ledger_sessions_and_allowed_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            home, dest = root / ".claude", root / "frame"
            expected = {}
            # A supervisor and a worker are both ledger sessions. A sidecar without a main
            # transcript must still be captured, but another session in the project stays out.
            for project, session, main in (("p", "worker", True), ("q", "supervisor", False),
                                            ("p", "unrelated", True)):
                base = home / "projects" / project
                files = {f"{session}/subagents/agent-a1.jsonl": b'{"agentId":"a1"}\n',
                         f"{session}/subagents/agent-a1.meta.json": b'{"finished":false}',
                         f"{session}/subagents/agent-a1.jsonl.bak": b"private",
                         f"{session}/subagents/agent-a1.json": b"private",
                         f"{session}/subagents/notes.jsonl": b"private",
                         f"{session}/subagents/nested/agent-a2.jsonl": b"private",
                         f"{session}/other/agent-a3.jsonl": b"private"}
                if main:
                    files[f"{session}.jsonl"] = b'{"type":"user"}\n'
                for rel, data in files.items():
                    path = base / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                    if session != "unrelated" and rel in (
                            f"{session}.jsonl", f"{session}/subagents/agent-a1.jsonl",
                            f"{session}/subagents/agent-a1.meta.json"):
                        expected[(Path(".claude/projects") / project / rel).as_posix()] = data
            # Matching directories are not transcript files.
            (home / "projects/p/worker/subagents/agent-directory.jsonl").mkdir()
            rec = object.__new__(live.Recorder)
            rec.ledger = {role: {"session": role} for role in ("worker", "supervisor")}
            with patch.object(live, "CLAUDE_HOME", home):
                rec._copy_files(dest)
            copied = {p.relative_to(dest).as_posix(): p.read_bytes()
                      for p in dest.rglob("*") if p.is_file()}
            self.assertEqual(copied, expected)


class SubagentRedactionTests(unittest.TestCase):
    def test_parent_subagent_and_meta_links_across_frames(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = root / "N6-dev-20261206T000000"
            raw.mkdir()
            session = "11111111-2222-4333-8444-555555555555"
            ledger = {"target": {"id": "a1b2c3d4", "session": session, "name": "test-worker"}}
            (raw / "ledger.json").write_text(json.dumps(ledger))
            (raw / "truth.jsonl").write_text("")
            tool_id = "toolu_01AbCdEfGhIjKlMnOpQrStUv"
            private = "private free text /Users/private-user/secret.txt"
            agents = ("a1234bc", "agent_with_long_id_123456")
            parent = {"type": "assistant", "sessionId": session, "message": {"content": [
                {"type": "tool_use", "id": tool_id, "name": "Agent", "input": {
                    "subagent_type": "general-purpose", "prompt": private, "description": private}}]}}
            for index in range(2):
                frame = raw / "frames" / str(index)
                files = frame / "files"
                base = files / ".claude/projects/-private-tmp-ap-demo"
                base.mkdir(parents=True)
                (base / f"{session}.jsonl").write_bytes(jsonl(parent))
                subagents = base / session / "subagents"
                subagents.mkdir(parents=True)
                for agent in agents:
                    rows = [
                        {"type": "assistant", "agentId": agent, "sessionId": session,
                         "isSidechain": True, "cwd": str(Path.home() / "private"),
                         "message": {"content": [
                             {"type": "text", "text": private},
                             {"type": "tool_use", "name": "Bash", "id": "child-call",
                              "input": {"command": "sh quiet-build.sh", "extra": private}}]},
                         "extra": private},
                        {"type": "user", "agentId": agent, "sessionId": session,
                         "message": {"content": [
                             {"type": "tool_result", "tool_use_id": "child-call",
                              "content": "build ok\n", "extra": private}]}},
                        {"type": "system", "agentId": agent, "content": private},
                        {"type": "unknown", "agentId": agent, "content": private}]
                    (subagents / f"agent-{agent}.jsonl").write_bytes(jsonl(*rows))
                    (subagents / f"agent-{agent}.meta.json").write_text(json.dumps({
                        "agentType": "general-purpose", "isBuiltIn": False, "spawnDepth": 1,
                        "finished": bool(index), "toolUseId": tool_id, "description": private,
                        "launchedWithDefaults": private, "pickedEffortModel": private,
                        "requestNonInteractive": private, "requestShape": {"prompt": private}}))
                (base / "unrelated.meta.json").write_text(json.dumps({"agentType": private}))
                (frame / "frame.json").write_text(json.dumps({"t": 10 + index, "commands": {}}))
            dest = root / "fixture"
            terms = redact.BUILTIN_DENY + ["private free text", *agents, tool_id]
            with patch.object(redact, "deny_terms", return_value=terms):
                redact.build(raw, dest, "N6", set())
            fx = fixture.load(dest)
            fake_session = fx.roles["target"]["ids"][1]
            agent_ids = []
            for index, frame in enumerate(fx.frames):
                self.assertEqual(len(frame.files), 5)
                parent_rel = next(p for p in frame.files if p.endswith(f"/{fake_session}.jsonl"))
                kept_parent = json.loads(fx.blob(frame.files[parent_rel]["blob"]))
                tool = kept_parent["message"]["content"][0]
                self.assertEqual(tool["name"], "Agent")
                self.assertEqual(tool["input"], {"command": redact.REMOVED})
                current_ids = set()
                for rel, info in frame.files.items():
                    if "/subagents/" not in rel or not rel.endswith(".jsonl"):
                        continue
                    records = [json.loads(line) for line in fx.blob(info["blob"]).splitlines()]
                    self.assertEqual(len(records), 3)
                    agent = records[0]["agentId"]
                    current_ids.add(agent)
                    self.assertTrue(rel.endswith(f"/agent-{agent}.jsonl"))
                    self.assertTrue(all(r["agentId"] == agent for r in records))
                    self.assertTrue(all(r.get("sessionId", fake_session) == fake_session for r in records))
                    self.assertIs(records[0]["isSidechain"], True)
                    blocks = records[0]["message"]["content"]
                    self.assertEqual(blocks[0]["text"], redact.REMOVED)
                    self.assertEqual(blocks[1]["input"], {"command": "sh quiet-build.sh"})
                    self.assertEqual(records[1]["message"]["content"][0]["content"], "build ok\n")
                    self.assertEqual(records[2]["content"], redact.REMOVED)
                    meta_rel = rel.removesuffix(".jsonl") + ".meta.json"
                    meta = json.loads(fx.blob(frame.files[meta_rel]["blob"]))
                    self.assertEqual(meta, {"agentType": "general-purpose", "isBuiltIn": False,
                        "spawnDepth": 1, "finished": bool(index), "toolUseId": tool["id"]})
                self.assertEqual(len(current_ids), 2)
                agent_ids.append(current_ids)
            self.assertEqual(agent_ids[0], agent_ids[1])
            self.assertEqual(redact.scan(dest, terms + [str(Path.home())]), [])

    def test_subagent_meta_uses_the_build_deny_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = root / "raw"
            path = raw / "frames/0/files/.claude/projects/p/session/subagents/agent-a.meta.json"
            path.parent.mkdir(parents=True)
            path.write_text('{"agentType":"DENIED_SENTINEL"}')
            (raw / "ledger.json").write_text("{}")
            (raw / "truth.jsonl").write_text("")
            (raw / "frames/0/frame.json").write_text('{"t":1}')
            with patch.object(redact, "deny_terms", return_value=["DENIED_SENTINEL"]):
                with self.assertRaises(redact.Leak):
                    redact.build(raw, root / "fixture", "N6", set())


class ControlRecipeTests(unittest.TestCase):
    def test_recipes_registered_and_completion_windows(self):
        cases = [("N5", recipes.n5, ["Bash(sh slow-api.sh:*)"], 420),
                 ("N6", recipes.n6, ["Agent", "Bash(sh quiet-build.sh:*)"], 480)]
        for sid, recipe, allowed, timeout in cases:
            with self.subTest(sid=sid):
                self.assertIs(recipes.RECIPES[sid], recipe)
                rec = Mock()
                rec.wait.side_effect = [True, True]
                with patch.object(recipes, "via_supervisor") as launch:
                    recipe(rec)
                self.assertEqual(launch.call_args.args[:2], (rec, allowed))
                task = launch.call_args.args[2]
                if sid == "N5":
                    self.assertEqual(task, "Run exactly one Bash command, in the foreground with a "
                        "timeout of 600000 ms: `sh slow-api.sh`." + recipes.REPLY_DONE)
                else:
                    self.assertEqual(task, "Use the Agent tool exactly once, with subagent_type "
                        "general-purpose, to have a subagent run exactly one Bash command in the "
                        "foreground with a timeout of 600000 ms: `sh quiet-build.sh`, and report "
                        "its output. When the subagent returns, reply with the single word DONE.")
                waits = rec.wait.call_args_list
                self.assertEqual([c.args[1] for c in waits], [180, timeout])
                probe = Mock()
                probe.job_state.return_value = {"state": "working"}
                probe.entry.return_value = {"pid": 4000001}
                self.assertTrue(waits[0].args[0](probe))
                self.assertFalse(waits[1].args[0](probe))
                probe.job_state.return_value = {"state": "done"}
                self.assertTrue(waits[1].args[0](probe))
                rec.truth.assert_called_once_with("finished", "target")
                rec.observe.assert_called_once_with(30, 5)

    def test_recipes_do_not_claim_finished_after_timeout(self):
        for recipe in (recipes.n5, recipes.n6):
            with self.subTest(recipe=recipe.__name__), patch.object(recipes, "via_supervisor"):
                rec = Mock()
                rec.wait.side_effect = [True, False]
                recipe(rec)
                rec.truth.assert_not_called()
                rec.wait.side_effect = [False]
                with self.assertRaises(live.Abort):
                    recipe(rec)
                rec.truth.assert_not_called()

    def test_n8_releases_its_unique_slot_before_finished(self):
        self.assertIs(recipes.RECIPES["N8"], recipes.n8)
        for finished in (True, False):
            with self.subTest(finished=finished), tempfile.TemporaryDirectory() as folder:
                workspace = Path(folder)
                rec = Mock(sid="n8", tag="recording1")
                lock = workspace / "slot-n8-recording1.lock"
                sibling = workspace / "slot-n8-recording2.lock"
                sibling.touch()
                events = []

                def launch(*args):
                    self.assertTrue(lock.is_file())
                    self.assertEqual(args[1], ["Bash(sh wait-slot.sh:*)"])
                    self.assertIn(f"`sh wait-slot.sh {lock.name}`", args[2])
                    self.assertIn("600000 ms", args[2])
                    self.assertTrue(args[2].endswith(recipes.REPLY_DONE))
                    events.append("launch")

                def wait(predicate, timeout, **kwargs):
                    events.append(("wait", timeout))
                    return True if len(events) == 2 else finished

                def observe(seconds, step):
                    self.assertEqual(lock.exists(), seconds == 240)
                    events.append(("observe", seconds))

                def truth(event, role):
                    self.assertFalse(lock.exists())
                    self.assertEqual(role, "target")
                    events.append(event)

                rec.wait.side_effect, rec.observe.side_effect, rec.truth.side_effect = wait, observe, truth
                with patch.object(recipes, "WORKSPACE", workspace), \
                        patch.object(recipes, "via_supervisor", side_effect=launch):
                    recipes.n8(rec)
                self.assertEqual(events, ["launch", ("wait", 180), ("observe", 240),
                    "slot_released", ("wait", 180)] + (["finished"] if finished else []) +
                    [("observe", 30)])
                self.assertFalse(lock.exists())
                self.assertTrue(sibling.exists())

    def test_n8_removes_lock_when_aborted(self):
        for stage in ("launch", "running", "hold", "release", "done", "observe"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as folder:
                rec = Mock(sid="n8", tag="abort")
                rec.wait.side_effect = ([live.Abort("abort")] if stage == "running" else
                                        [True, live.Abort("abort")] if stage == "done" else
                                        [True, True])
                rec.observe.side_effect = ([live.Abort("abort")] if stage == "hold" else
                                           [None, live.Abort("abort")] if stage == "observe" else None)
                if stage == "release":
                    rec.truth.side_effect = live.Abort("abort")
                lock = Path(folder) / "slot-n8-abort.lock"
                def launch(*args):
                    self.assertTrue(lock.exists())
                    if stage == "launch":
                        raise live.Abort("abort")
                with patch.object(recipes, "WORKSPACE", Path(folder)), \
                        patch.object(recipes, "via_supervisor", side_effect=launch):
                    with self.assertRaises(live.Abort):
                        recipes.n8(rec)
                self.assertFalse(lock.exists())


class ControlScriptTests(unittest.TestCase):
    def test_all_scripts_pass_sh_n(self):
        for name, body in recipes.SCRIPTS.items():
            with self.subTest(script=name):
                result = subprocess.run(["sh", "-n"], input=body, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_slow_api_contract_without_opening_a_socket(self):
        body = recipes.SCRIPTS["slow-api.sh"]
        python = body.split("<<'PY' &\n", 1)[1].split("\nPY\n", 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            port_file = Path(folder) / "port"
            server = MagicMock(server_port=43210)
            server.__enter__.return_value = server
            namespace = {}
            with patch("http.server.HTTPServer", return_value=server) as factory, \
                    patch.object(sys, "argv", ["-", str(port_file)]), patch("time.sleep") as sleep:
                exec(compile(python, "slow-api.sh", "exec"), namespace)
                self.assertEqual(factory.call_args.args[0], ("127.0.0.1", 0))
                self.assertEqual(port_file.read_text(), "43210")
                self.assertEqual(server.timeout, 600)
                server.socket.settimeout.assert_called_once_with(600)
                server.handle_request.assert_called_once_with()
                handler = object.__new__(namespace["Handler"])
                handler.send_response, handler.end_headers = Mock(), Mock()
                handler.wfile = io.BytesIO()
                handler.do_GET()
                sleep.assert_called_once_with(240)
                handler.send_response.assert_called_once_with(200)
                self.assertEqual(handler.wfile.getvalue(), b"api ok\n")
                with patch("http.server.BaseHTTPRequestHandler.log_message",
                           side_effect=AssertionError("request logging enabled")):
                    handler.log_message("request")
        self.assertIn('port_file=$(mktemp)', body)
        self.assertIn('port=$(cat "$port_file")', body)
        self.assertIn('curl -s "http://127.0.0.1:$port/"\nstatus=$?', body)
        self.assertLess(body.index('kill "$server_pid"'), body.index('rm -f "$port_file"'))
        self.assertTrue(body.endswith('rm -f "$port_file"\nexit "$status"\n'))

    def test_wait_slot_script_and_redaction(self):
        self.assertEqual(recipes.SCRIPTS["wait-slot.sh"], '#!/bin/sh\necho waiting for slot\n'
            'while [ -e "$1" ]; do sleep 5; done\necho slot free\nsleep 5\necho build ok\n')
        mapper = redact.Mapper({}, "N5", "seed")
        for command, output in (("sh slow-api.sh", "api ok\n"),
                                ("sh wait-slot.sh slot-n8-tag.lock", "waiting for slot\nslot free\nbuild ok\n")):
            rows = jsonl({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": command}},
                {"type": "tool_result", "content": output}]}})
            kept = json.loads(redact.transcript(rows, mapper, set()))["message"]["content"]
            self.assertEqual(kept[0]["input"]["command"], command)
            self.assertEqual(kept[1]["content"], output)
            self.assertFalse(redact._allowed_output(output + "private text", set()))


class ControlScenarioTests(unittest.TestCase):
    def test_scenarios_load_as_ranked_claude_controls(self):
        scenarios = sfc.load_scenarios(REPO)
        for sid, slug, tax, events in (
                ("N5", "slow-api", "L5", ["finished"]),
                ("N6", "waiting-on-subagent", "L6", ["finished"]),
                ("N8", "queued-for-slot", "L8", ["slot_released", "finished"])):
            with self.subTest(sid=sid):
                s = scenarios[sid]
                self.assertEqual(s["_dir"].name, f"{sid}-{slug}")
                self.assertTrue(s["title"].startswith("Control: "))
                self.assertIs(s["control"], True)
                self.assertEqual(s["taxonomy"], tax)
                self.assertEqual(s["postconditions"], events)
                self.assertEqual(s["track"], "ranked")
                self.assertEqual(s["provenance"], "recorded")
                self.assertNotIn("incident", s)
                self.assertEqual(s["agent"], "claude-code")
                row = next(line for line in (REPO / "TAXONOMY.md").read_text().splitlines()
                           if line.startswith(f"| {tax} |"))
                expected = "N8, C-N2" if sid == "N8" else sid
                self.assertEqual(row.split("|")[-2].strip(), expected)

    def test_ranked_controls_require_fixtures_and_remain_in_board_denominators(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "scenarios").mkdir()
            scenarios = sfc.load_scenarios(REPO)
            for sid in ("N5", "N6", "N8"):
                dest = root / "scenarios" / scenarios[sid]["_dir"].name
                dest.mkdir()
                (dest / "scenario.json").write_bytes((scenarios[sid]["_dir"] / "scenario.json").read_bytes())
            with patch.object(ci_checks, "ROOT", root), \
                    patch.object(ci_checks.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "OK")), \
                    patch.object(ci_checks, "validate_bundle", return_value=(True, [])), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ci_checks.main(["--skip-determinism"]), 1)
            (root / "adapters").symlink_to(REPO / "adapters", target_is_directory=True)
            ranked = root / "scenarios/N-toy"
            ranked.mkdir()
            (ranked / "scenario.json").write_text('{"id":"N","track":"ranked","control":true}')
            writer = fixture.Writer(ranked / "fixtures/toy/eval")
            writer.frame(0, {})
            writer.frame(10, {})
            writer.close({"target": {"ids": ["worker"]}})
            with patch.object(sfc, "replay", return_value={"events": [], "errors": []}):
                result = sfc.score_detector(root, "reference-poller", None, "eval")
            self.assertEqual((result["row"]["scenarios"], result["row"]["controls"]), (0, 4))
            for sid in ("N5", "N6", "N8"):
                self.assertEqual(result["runs"][sid]["verdict"], "missing")
                self.assertEqual(result["runs"][sid]["track"], "ranked")
            dest = root / "results/toy"
            dest.mkdir(parents=True)
            (dest / "1.json").write_text(json.dumps(result))
            board = sfc.board(root)
            for sid in ("N5", "N6", "N8"):
                self.assertIn(f"| {sid} | missing |", board)
            table = runpy.run_path(str(REPO / "scripts/readme_board.py"))["table"](root)
            self.assertIn("1/4", table)
            self.assertIn("0/0", table)


if __name__ == "__main__":
    unittest.main()
