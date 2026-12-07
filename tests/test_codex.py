"""Codex raw-contract redaction and replay regressions. No agent CLI is launched."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "runner"))
import fixture
import rebuild
import redact
import sfc

DETECTOR = REPO / "adapters/detectors/codex-rollout-reader"
THREAD = "11111111-2222-4333-8444-555555555555"
ROLLOUT = f".codex/sessions/2026/12/06/rollout-2026-12-06T00-00-00-{THREAD}.jsonl"
NAME = "sfc-c-s01-target"
SECRET = "PRIVATE_SENTINEL_42"
PROMPT = "Run sh slow-step.sh and reply DONE."


def lines(rows):
    return ("\n".join(json.dumps(row) for row in rows) + "\n").encode()


def record(kind, payload, t=1000):
    return {"timestamp": t, "type": kind, "payload": payload}


def event(kind, t=1000, **fields):
    return record("event_msg", {"type": kind, **fields}, t)


def item(kind, t=1000, **fields):
    return record("response_item", {"type": kind, **fields}, t)


def initial():
    return [record("session_meta", {"id": THREAD, "cwd": "/private/tmp/sfc-codex",
                                   "base_instructions": SECRET, "creator_id": SECRET}),
            event("task_started")]


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.raw = self.root / "raw" / "C-S01-dev-20261206T000000"
        self.raw.mkdir(parents=True)
        (self.raw / "ledger.json").write_text(json.dumps({"target": {
            "agent": "codex", "thread": THREAD, "pid": 123, "name": NAME}}))
        (self.raw / "truth.jsonl").write_text(json.dumps({"t": 1000, "event": "launched", "role": "target"}) + "\n")
        (self.raw / "frames").mkdir()
        self.n = 0

    def frame(self, t, rows=None, *, procs=(123,), err=None, mtime=1000, run=None, index=True):
        folder = self.raw / "frames" / f"{self.n:05d}"
        folder.mkdir()
        self.n += 1
        files = {}
        if rows is not None:
            files[ROLLOUT] = rows if isinstance(rows, bytes) else lines(rows)
        if index:
            files[".codex/session_index.jsonl"] = lines([{"id": THREAD, "thread_name": NAME,
                                                         "updated_at": "2026-12-06T00:00:00Z",
                                                         "account_id": SECRET}])
        if err is not None:
            files["work/run.err"] = err.encode()
        if run is not None:
            files["work/run.jsonl"] = run if isinstance(run, bytes) else lines(run)
        for rel, data in files.items():
            target = folder / "files" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            os.utime(target, (9999, 9999))  # prove metadata, rather than copied-file stats, wins
        (folder / "frame.json").write_text(json.dumps({"t": t, "captured": [t - .1, t],
            "commands": {}, "procs": list(procs), "mtimes": {rel: mtime for rel in files}}))

    def build(self):
        dest = self.root / f"fixture-{len(list(self.root.glob('fixture-*')))}"
        with patch.object(redact, "deny_terms", return_value=redact.BUILTIN_DENY):
            redact.build(self.raw, dest, "C-S01", {PROMPT})
        return fixture.load(dest)

    def replay(self):
        result = sfc.replay(DETECTOR, self.build())
        self.assertEqual(result["errors"], [], result)
        return result["events"]

    def states(self, events):
        return [(e["t"], e["state"]) for e in events]

    def test_redaction_allowlists_and_identifier_links(self):
        rows = initial() + [
            record("turn_context", {"cwd": "/private/tmp/sfc-codex", "approval_policy": "never",
                                    "model": "gpt-5.4", "git": {"branch": SECRET}, "user_id": 123}),
            item("message", role="user", content=[{"type": "input_text", "text": PROMPT}]),
            item("message", role="assistant", content=[{"type": "output_text", "text": SECRET}]),
            item("message", role="assistant", content=[{"type": "output_text", "text": "DONE"}]),
            item("reasoning", encrypted_content=SECRET, summary=[{"text": SECRET}]),
            event("item_completed", item={"type": "reasoning", "encrypted_content": SECRET}),
            item("function_call", call_id="call-private-non-uuid", name="exec_command",
                 arguments=json.dumps({"cmd": "sh slow-step.sh", "yield_time_ms": 1000,
                                       "description": SECRET, "extra": {"text": SECRET}})),
            item("function_call_output", call_id="call-private-non-uuid", output=(
                "Chunk ID: private_chunk\nWall time: 1.001 seconds\nProcess exited with code 0\nFinal output:\ntick 1\n")),
            item("custom_tool_call", call_id="custom-private", name="exec_command", input="sh hang.sh"),
            item("custom_tool_call_output", call_id="custom-private", output={
                "output": "tick 2\n", "exit_code": 0, "account_id": 123,
                "metadata": {"duration_ms": 10, "account_id": 123, "text": SECRET}}),
            event("token_count", info={"total_token_usage": {"input_tokens": 7, "account_id": 42},
                                       "last_token_usage": {"output_tokens": 3},
                                       "model_context_window": 100, "user_id": 42},
                  rate_limits={"primary": {"used_percent": 5, "window_minutes": 60,
                                           "resets_at": 2000, "account_id": 42}, "account_id": 42}),
            event("task_complete", 1010, last_agent_message="DONE", creator_id=SECRET)]
        run = [{"type": "thread.started", "thread_id": THREAD},
               {"type": "item.started", "item": {"id": "call-private-non-uuid", "type": "command_execution",
                   "command": "sh slow-step.sh", "status": "in_progress", "extra": SECRET}},
               {"type": "item.completed", "item": {"id": "reason-private", "type": "reasoning", "text": SECRET}},
               {"type": "turn.completed", "usage": {"input_tokens": 7, "account_id": 42}}]
        self.frame(1010, rows, run=run, err=("OpenAI Codex v0.166.0 (research preview)\n"
            "codex-cli 0.166.0 " + SECRET + "\n" + SECRET + "\n" + redact.CODEX_STDIN + "\n"))
        fx = self.build()
        frame = fx.frames[0]
        text = "\n".join(fx.blob(info["blob"]).decode() for info in frame.files.values())
        for private in (SECRET, THREAD, "call-private-non-uuid", "custom-private", "private_chunk", "account_id",
                        "creator_id", "base_instructions", "encrypted_content", "reasoning", "/private/tmp/sfc-codex"):
            self.assertNotIn(private, text)
        tid = fx.roles["target"]["ids"][0]
        path = next(rel for rel in frame.files if rel.startswith(".codex/sessions/"))
        self.assertIn(tid, path)
        self.assertNotIn(THREAD, path)
        rollout = [json.loads(line) for line in fx.blob(frame.files[path]["blob"]).splitlines()]
        self.assertEqual(rollout[0]["payload"]["id"], tid)
        self.assertEqual(rollout[0]["payload"]["cwd"], "/home/sfc/work")
        call = next(r["payload"] for r in rollout if r["payload"].get("type") == "function_call")
        output = next(r["payload"] for r in rollout if r["payload"].get("type") == "function_call_output")
        run_rows = [json.loads(line) for line in fx.blob(frame.files["work/run.jsonl"]["blob"]).splitlines()]
        self.assertEqual(call["call_id"], output["call_id"])
        self.assertEqual(call["call_id"], run_rows[1]["item"]["id"])
        self.assertEqual(json.loads(call["arguments"]), {"cmd": "sh slow-step.sh", "yield_time_ms": 1000})
        self.assertEqual(run_rows[0]["thread_id"], tid)
        self.assertEqual(json.loads(fx.blob(frame.files[".codex/session_index.jsonl"]["blob"]))["id"], tid)
        self.assertEqual({v["mtime"] for v in frame.files.values()}, {1000})
        self.assertEqual(fx.truth, [{"t": 1000, "event": "launched", "worker": "target"}])
        self.assertEqual(frame.procs, [4000001])
        self.assertIn(PROMPT, text)
        self.assertIn("tick 1", text)
        self.assertIn("duration_ms", text)
        self.assertEqual(fx.blob(frame.files["work/run.err"]["blob"]),
            ("OpenAI Codex v0.166.0 (research preview)\n" + redact.CODEX_STDIN + "\n").encode())

    def test_output_and_messages_do_not_trust_all_caps_or_unknown_lines(self):
        self.frame(1000, initial() + [item("message", content="SECRET_ALL_CAPS"),
            item("function_call_output", call_id="a", output="tick 1\nSECRET_ALL_CAPS\n"),
            item("function_call", call_id="b", name="exec_command", arguments='{"cmd":"cat secrets"}')])
        fx = self.build()
        text = "\n".join(fx.blob(v["blob"]).decode() for v in fx.frames[0].files.values())
        self.assertNotIn("SECRET_ALL_CAPS", text)
        self.assertNotIn("cat secrets", text)
        self.assertIn(redact.REMOVED, text)

    def test_queued_command_and_slot_output_survive_both_codex_streams_without_private_text(self):
        command = 'sh wait-slot.sh slot-20261206T010203.lock'
        output = 'waiting for slot\nslot free\nbuild ok\n'
        private_home = '/Users/private-catalogue-owner'
        private_call = 'private-queued-call'
        rows = initial() + [
            item('function_call', call_id=private_call, name='exec_command',
                 arguments=json.dumps({'cmd':command, 'description':SECRET})),
            event('exec_command_begin', call_id=private_call,
                  command=['/bin/sh','-lc',command], cwd=private_home, account_id=SECRET),
            item('function_call_output', call_id=private_call, output=output),
            item('function_call_output', call_id='private-output', output=private_home + '\n' + SECRET),
            item('message', role='user', content=SECRET)]
        run = [{'type':'thread.started','thread_id':THREAD},
               {'type':'item.started','item':{'type':'command_execution','id':private_call,
                    'command':command,'status':'in_progress','cwd':private_home,'private':SECRET}},
               {'type':'item.completed','item':{'type':'command_execution','id':private_call,
                    'command':command,'status':'completed','aggregated_output':output,'exit_code':0}},
               {'type':'item.completed','item':{'type':'agent_message','id':'private-message',
                    'text':private_home + SECRET}}]
        self.frame(1010, rows, run=run)
        dest = self.root/'queued-fixture'
        with patch.object(redact, 'deny_terms', return_value=redact.BUILTIN_DENY):
            redact.build(self.raw, dest, 'C-N2', set())
        fx = fixture.load(dest)
        frame = fx.frames[0]
        rollout_path = next(rel for rel in frame.files if rel.startswith('.codex/sessions/'))
        rollout = [json.loads(line) for line in fx.blob(frame.files[rollout_path]['blob']).splitlines()]
        calls = [row['payload'] for row in rollout]
        self.assertEqual(json.loads(next(row['arguments'] for row in calls
            if row.get('type') == 'function_call')), {'cmd':command})
        self.assertEqual(next(row['command'] for row in calls
            if row.get('type') == 'exec_command_begin'), ['/bin/sh','-lc',command])
        self.assertEqual(next(row['output'] for row in calls
            if row.get('type') == 'function_call_output'), output)
        run_rows = [json.loads(line) for line in fx.blob(frame.files['work/run.jsonl']['blob']).splitlines()]
        self.assertEqual(run_rows[1]['item']['command'], command)
        self.assertEqual(run_rows[2]['item']['command'], command)
        self.assertEqual(run_rows[2]['item']['aggregated_output'], output)
        self.assertEqual(run_rows[1]['item']['id'], run_rows[2]['item']['id'])
        self.assertEqual(run_rows[1]['item']['id'], next(row['call_id'] for row in calls
            if row.get('type') == 'function_call'))
        text = '\n'.join(p.read_text() for p in dest.rglob('*') if p.is_file())
        for private in (SECRET, THREAD, private_home, private_call, 'private-output', 'private-message'):
            self.assertNotIn(private, text)
        self.assertIn(redact.REMOVED, text)

    def test_nested_policy_and_encoded_output_use_explicit_schemas(self):
        self.frame(1000, initial() + [record("turn_context", {
            "cwd": "/private/tmp/sfc-codex", "approval_policy": {"reject": {
                "sandbox_approval": True, "rules": False, "mcp_elicitations": True,
                "private": SECRET}, "extra": SECRET}, "model": "gpt-5.4"}),
            item("function_call_output", call_id="call-a", output=json.dumps({
                "output": "build ok\n", "metadata": {"exit_code": 0, "user_id": 42}, "private": SECRET}))])
        fx = self.build()
        rel = next(rel for rel in fx.frames[0].files if rel.startswith(".codex/sessions/"))
        rows = [json.loads(line) for line in fx.blob(fx.frames[0].files[rel]["blob"]).splitlines()]
        policy = next(r["payload"]["approval_policy"] for r in rows if r["type"] == "turn_context")
        self.assertEqual(policy, {"reject": {"sandbox_approval": True, "rules": False, "mcp_elicitations": True}})
        output = json.loads(rows[-1]["payload"]["output"])
        self.assertEqual(output, {"output": "build ok\n", "metadata": {"exit_code": 0}})
        self.assertNotIn(SECRET, json.dumps(rows))

    def test_allowed_command_arguments_and_trusted_prompt_paths_are_mapped(self):
        command = "sh slow-step.sh /private/tmp/sfc-codex " + str(Path.home())
        prompt = "Run " + command
        self.frame(1000, initial() + [item("function_call", call_id="mapped", name="exec_command",
            arguments=json.dumps({"cmd": command})), item("message", role="user", content=prompt)],
            run=[{"type": "thread.started", "thread_id": THREAD}, {"type": "item.started", "item": {
                "type": "command_execution", "id": "mapped", "command": command}}])
        dest = self.root / "mapped"
        with patch.object(redact, "deny_terms", return_value=redact.BUILTIN_DENY):
            redact.build(self.raw, dest, "C-S01", {prompt})
        text = "\n".join(p.read_text() for p in (dest / "blobs").iterdir())
        self.assertNotIn("/private/tmp/sfc-codex", text)
        self.assertNotIn(str(Path.home()), text)
        self.assertIn("sh slow-step.sh /home/sfc/work /home/sfc", text)

    def test_task_timing_keeps_only_explicit_validated_fields(self):
        self.frame(1001, [record("session_meta", {"type": "session_meta", "id": THREAD}),
            event("task_started", started_at=1000, start_time="2026-12-06T00:00:00Z", account_number=123),
            event("task_complete", 1001, completed_at=1001, end_time=1001, timestamp=1001,
                  duration_ms=1000, duration=1, user_id=777, private=SECRET)])
        fx = self.build()
        rel = next(rel for rel in fx.frames[0].files if rel.startswith(".codex/sessions/"))
        rows = [json.loads(line) for line in fx.blob(fx.frames[0].files[rel]["blob"]).splitlines()]
        self.assertEqual(rows[0]["payload"]["type"], "session_meta")
        self.assertEqual(rows[1]["payload"], {"type": "task_started", "started_at": 1000,
                                            "start_time": "2026-12-06T00:00:00Z"})
        self.assertEqual(rows[2]["payload"], {"type": "task_complete", "completed_at": 1001,
            "end_time": 1001, "timestamp": 1001, "duration_ms": 1000, "duration": 1})

    def test_legacy_stat_mtime_fallback(self):
        self.frame(1000, initial())
        path = self.raw / "frames/00000/frame.json"
        meta = json.loads(path.read_text())
        del meta["mtimes"]
        path.write_text(json.dumps(meta))
        self.assertEqual({v["mtime"] for v in self.build().frames[0].files.values()}, {9999})

    def test_crash_uses_single_run_process_table(self):
        self.frame(1000, initial())
        self.frame(1001, initial(), procs=())
        self.assertEqual(self.states(self.replay()), [(1001, "crashed")])

    def test_stdin_threshold_and_mtime_reset_even_same_filtered_bytes(self):
        err = redact.CODEX_STDIN + "\n"
        self.frame(1000, None, err=err)
        self.frame(1059.999, None, err=err)
        self.frame(1060, None, err=err)
        self.frame(1061, None, err=err + SECRET + "\n", mtime=1061)
        self.frame(1120.999, None, err=err, mtime=1061)
        self.frame(1121, None, err=err, mtime=1061)
        self.assertEqual(self.states(self.replay()), [(1060, "silent_command"), (1121, "silent_command")])

    def test_stdin_line_after_the_turn_started_is_not_a_wait(self):
        # Codex 0.166 prints the stdin line at start even with stdin from /dev/null (C-N1 dev):
        # once its turn has started, the line says nothing about waiting.
        err = redact.CODEX_STDIN + "\n"
        run = [{"type": "thread.started", "thread_id": THREAD}, {"type": "turn.started"}]
        self.frame(1000, None, err=err, run=run)
        self.frame(1100, None, err=err, run=run)
        self.assertEqual(self.states(self.replay()), [])

    def test_a_run_without_a_thread_is_named_by_its_pid(self):
        # C-S02: codex waits on stdin before it starts a thread, so only its process shows it.
        (self.raw / "ledger.json").write_text(json.dumps({"target": {
            "agent": "codex", "thread": "", "pid": 123, "name": NAME}}))
        err = redact.CODEX_STDIN + "\n"
        self.frame(1000, None, err=err, run=b"", index=False)
        self.frame(1061, None, err=err, run=b"", index=False)
        fx = self.build()
        mapped = str(fx.frames[0].procs[0])
        self.assertIn(mapped, fx.roles["target"]["ids"])
        events = self.replay()
        self.assertEqual(self.states(events), [(1061, "silent_command")])
        self.assertEqual(events[0]["worker"], mapped)

    def test_tool_threshold_and_only_last_call_matters(self):
        rows = initial() + [item("function_call", call_id="old", name="exec_command", arguments='{"cmd":"sh hang.sh"}')]
        self.frame(1599.999, rows)
        self.frame(1600, rows)
        rows += [item("custom_tool_call", 1601, call_id="last", name="exec_command", input="sh quiet-build.sh"),
                 item("custom_tool_call_output", 1602, call_id="last", output="build ok\n")]
        self.frame(2202, rows)
        self.assertEqual(self.states(self.replay()), [(1600, "silent_command")])

    def test_output_id_must_match_and_all_call_variants(self):
        for begin, end in (("function_call", "function_call_output"),
                           ("custom_tool_call", "custom_tool_call_output"),
                           ("exec_command_begin", "exec_command_end")):
            with self.subTest(begin=begin):
                # Reuse one recording with a fresh task for each variant.
                t = 1000 + self.n * 1000
                make = event if begin.startswith("exec_") else item
                rows = initial() + [event("task_started", t), make(begin, t, call_id="pending", name="exec_command",
                    arguments='{"cmd":"sh hang.sh"}', command=["/bin/sh", "-c", "sh hang.sh"]),
                    make(end, t + 1, call_id="different", output="tick 1")]
                self.frame(t + 600, rows)
                rows.append(make(end, t + 601, call_id="pending", output="tick 1"))
                self.frame(t + 1201, rows)
        events = self.replay()
        self.assertEqual([e["state"] for e in events], ["silent_command"] * 3)

    def test_quiet_four_minutes_then_complete_has_no_alarms(self):
        rows = initial() + [item("function_call", call_id="quiet", name="exec_command", arguments='{"cmd":"sh quiet-build.sh"}')]
        self.frame(1000, rows)
        self.frame(1240, rows)
        rows += [item("function_call_output", 1241, call_id="quiet", output="build ok\n"), event("task_complete", 1242)]
        self.frame(1242, rows, procs=())
        self.frame(2000, rows, procs=())
        self.assertEqual(self.states(self.replay()), [(1242, "done")])

    def test_new_start_resets_completion_and_pending_calls(self):
        rows = initial() + [item("function_call", call_id="old", name="exec_command", arguments='{"cmd":"sh hang.sh"}'),
                            event("task_complete", 1001)]
        self.frame(1001, rows, procs=())
        rows += [event("task_started", 2000)]
        self.frame(2000, rows)
        self.frame(2600, rows)
        self.frame(2601, rows, procs=())
        self.assertEqual(self.states(self.replay()), [(1001, "done"), (2601, "crashed")])

    def test_run_fallback_identifies_thread_and_matches_command_item(self):
        run = [{"type": "thread.started", "thread_id": THREAD}, {"type": "turn.started"},
               {"type": "item.started", "item": {"type": "command_execution", "id": "cmd-a", "command": "sh hang.sh"}}]
        self.frame(1599.999, None, run=run, index=False)
        self.frame(1600, None, run=run, index=False)
        run.append({"type": "item.completed", "item": {"type": "command_execution", "id": "cmd-a",
            "command": "sh hang.sh", "aggregated_output": "build ok", "exit_code": 0, "status": "completed"}})
        self.frame(1601, None, run=run, index=False)
        run.append({"type": "turn.completed", "usage": {"input_tokens": 10}})
        self.frame(1602, None, run=run, procs=(), index=False)
        self.assertEqual(self.states(self.replay()), [(1600, "silent_command"), (1602, "done")])

    def test_conflicting_thread_ids_are_adapter_errors_before_status(self):
        other = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        run_a = {"type": "thread.started", "thread_id": THREAD}
        run_b = {"type": "thread.started", "thread_id": other}
        complete = {"type": "turn.completed"}
        rollout_a = lines(initial() + [event("task_complete", 1001)])
        cases = {
            "within-run": {"work/run.jsonl": lines([run_a, run_b, complete])},
            "rollout-run": {ROLLOUT: rollout_a, "work/run.jsonl": lines([run_b, complete])},
            "rollout-index": {ROLLOUT: rollout_a, ".codex/session_index.jsonl": lines([{"id": other}])},
            "run-index": {"work/run.jsonl": lines([run_a, complete]),
                          ".codex/session_index.jsonl": lines([{"id": other}])},
            "within-index": {".codex/session_index.jsonl": lines([{"id": THREAD}, {"id": other}])},
        }
        for name, files in cases.items():
            with self.subTest(source=name):
                dest = self.root / ("conflict-" + name)
                writer = fixture.Writer(dest)
                writer.frame(1001, {rel: (data, 1001) for rel, data in files.items()}, procs=[])
                writer.close({"target": {"ids": [THREAD]}})
                result = sfc.replay(DETECTOR, fixture.load(dest))
                self.assertEqual(len(result["errors"]), 1, result)
                self.assertEqual(result["events"], [], result)

    def test_world_without_codex_identity_emits_no_status(self):
        dest = self.root / "claude-world"
        writer = fixture.Writer(dest)
        writer.frame(1000, {".claude/jobs/toy/state.json": (b'{"state":"done"}', 1000)}, procs=[])
        writer.close({"target": {"ids": ["toy"]}})
        result = sfc.replay(DETECTOR, fixture.load(dest))
        self.assertEqual(result["errors"], [], result)
        self.assertEqual(result["events"], [], result)

    def test_partial_final_record_is_ignored_but_bad_complete_record_is_error(self):
        self.frame(1000, lines(initial()) + b'{"type":')
        self.assertEqual(self.replay(), [])
        # Feed malformed world bytes directly so the redactor cannot hide corruption.
        dest = self.root / "corrupt"
        writer = fixture.Writer(dest)
        writer.frame(1000, {ROLLOUT: (lines(initial()) + b'{bad}\n', 1000)}, procs=[4000001])
        writer.close({"target": {"ids": [THREAD]}})
        result = sfc.replay(DETECTOR, fixture.load(dest))
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["events"], [])

    def test_rebuild_codex_without_prompt_file_and_idempotence(self):
        self.frame(1000, initial() + [item("message", role="user", content=PROMPT)])
        scenario = self.root / "catalogue/scenarios/C-S01-toy"
        scenario.mkdir(parents=True)
        (scenario / "scenario.json").write_text('{"id":"C-S01"}')
        dest = scenario / "fixtures/codex-0.166.0/dev"
        dest.mkdir(parents=True)
        (dest / "meta.json").write_text('{"recorded":"20261206T000000","codex":"0.166.0"}')
        (dest / "original").write_text("old fixture")
        # An arbitrary raw prompt file must not establish trust.
        (self.raw / "prompts.json").write_text(json.dumps([PROMPT]))
        for expected in ("changed", "unchanged"):
            with patch.object(redact, "deny_terms", return_value=redact.BUILTIN_DENY), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(rebuild.rebuild(self.raw.parent, self.root / "catalogue"), 0)
            self.assertIn(expected, out.getvalue())
            if expected == "changed":
                (self.raw / "prompts.json").unlink()
        fx = fixture.load(dest)
        text = "\n".join(p.read_text() for p in (dest / "blobs").iterdir())
        self.assertNotIn(PROMPT, text)
        self.assertTrue(fx.frames)


if __name__ == "__main__":
    unittest.main()
