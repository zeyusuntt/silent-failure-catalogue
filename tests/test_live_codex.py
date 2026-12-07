"""Codex live recorder tests: synthetic HOME, mocked subprocesses and signals only."""
from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / 'runner'))
import live
import live_codex as lc
import recipes_codex as rc
import recipes
import redact
import sfc


def lines(*rows):
    return b''.join(json.dumps(row).encode() + b'\n' for row in rows)


class RecorderCase(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.home, self.work = self.tmp / 'home', self.tmp / 'work'
        self.home.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {'HOME': str(self.home)}, clear=False))
        self.stack.enter_context(patch.object(lc, 'WORKSPACE', self.work))
        self.stack.enter_context(patch.object(rc, 'WORKSPACE', self.work))
        self.stack.enter_context(patch.object(lc.subprocess, 'run', side_effect=AssertionError('unmocked subprocess')))
        self.popen = self.stack.enter_context(patch.object(lc.subprocess, 'Popen'))
        self.proc = Mock(pid=4000001)
        self.proc.poll.return_value = None
        self.proc.wait.return_value = -9
        self.popen.return_value = self.proc
        self.start = self.stack.enter_context(patch.object(lc, 'proc_start', return_value='launch start'))
        self.command = self.stack.enter_context(patch.object(lc, 'proc_command', return_value='/usr/bin/codex exec --json'))
        self.kill = self.stack.enter_context(patch.object(lc.os, 'kill'))
        self.rec = lc.CodexRecorder('C-S01', self.tmp / 'raw', 1000)
        self.addCleanup(self.rec.cleanup)

    def stream(self, *rows):
        (self.work / 'run.jsonl').write_bytes(lines(*rows))

    def launch(self, thread='own-thread', *, open_stdin=False):
        def start(*args, **kwargs):
            if thread:
                kwargs['stdout'].write(lines({'type':'thread.started', 'thread_id':thread}))
                kwargs['stdout'].flush()
            return self.proc
        self.popen.side_effect = start
        return self.rec.launch('target', '' if open_stdin else 'synthetic task', open_stdin=open_stdin)

    def rollout(self, thread='own-thread', *rows):
        p = self.home / '.codex/sessions/2026/12/06' / f'rollout-time-{thread}.jsonl'
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(lines({'type':'session_meta','payload':{'id':thread}}, *rows))
        return p


class LaunchTests(RecorderCase):
    def test_exact_argv_default_model_devnull_detached_and_persisted_identity(self):
        with patch.dict(os.environ, {}, clear=True):
            self.launch()
        args, kw = self.popen.call_args
        self.assertEqual(args[0], ['codex','exec','--json','--skip-git-repo-check','--sandbox',
                                   'workspace-write','-c','approval_policy="never"','-c','model_reasoning_effort="low"','-m',
                                   'gpt-6-luna','synthetic task'])
        self.assertEqual(kw['stdin'], subprocess.DEVNULL)
        self.assertTrue(kw['start_new_session'])
        self.assertEqual(kw['cwd'], str(self.work))
        self.assertEqual(Path(kw['stdout'].name) if isinstance(kw['stdout'].name, str) else
                         self.work / 'run.jsonl', self.work / 'run.jsonl')
        self.assertTrue(kw['stdout'].closed)
        self.assertEqual(json.loads((self.rec.raw/'ledger.json').read_text()), {'target':{
            'agent':'codex','thread':'own-thread','pid':4000001,'name':'sfc-C-S01-target'}})
        self.assertEqual(self.rec._children['target'][1], 'launch start')

    def test_model_environment_override(self):
        with patch.dict(os.environ, {'SFC_CODEX_MODEL':'custom-model'}):
            self.launch()
        self.assertEqual(self.popen.call_args.args[0][-2], 'custom-model')

    def test_empty_task_pipe_read_closed_write_held_and_no_thread(self):
        self.launch('', open_stdin=True)
        read_fd = self.popen.call_args.kwargs['stdin']
        write_fd = self.rec._children['target'][3]
        with self.assertRaises(OSError):
            os.fstat(read_fd)
        os.fstat(write_fd)
        self.assertEqual(self.popen.call_args.args[0][-1], '')
        self.assertEqual(self.rec.ledger['target']['thread'], '')
        self.rec.frame()
        self.assertEqual(self.rec.snapshot['procs'], [4000001])
        self.assertEqual(set(self.rec.snapshot['files']), {'work/run.jsonl','work/run.err'})
        self.rec.cleanup()
        with self.assertRaises(OSError):
            os.fstat(write_fd)

    def test_duplicate_launch_rejected_before_redirect_truncation(self):
        self.launch()
        saved = (self.work/'run.jsonl').read_bytes()
        with self.assertRaises(lc.Abort):
            self.rec.launch('target', 'other')
        self.assertEqual((self.work/'run.jsonl').read_bytes(), saved)
        self.assertEqual(self.popen.call_count, 1)

    def test_ledger_persisted_before_launch_identity_capture_failure(self):
        self.start.side_effect = OSError('failed ps')
        with self.assertRaises(OSError):
            self.launch()
        self.assertEqual(json.loads((self.rec.raw/'ledger.json').read_text())['target']['pid'],4000001)
        self.assertEqual(self.rec.cleanup(), ['target'])
        self.kill.assert_not_called()

    def test_second_recorder_cannot_mutate_shared_workspace(self):
        self.launch()
        original = (self.work/'run.jsonl').read_bytes()
        with self.assertRaisesRegex(lc.Abort, 'another Codex'):
            lc.CodexRecorder('C-S02', self.tmp/'raw2', 30)
        self.assertEqual((self.work/'run.jsonl').read_bytes(), original)
        self.rec.cleanup()
        other = lc.CodexRecorder('C-S02', self.tmp/'raw3', 30)
        other.cleanup()

    def test_stream_thread_discovered_even_after_fast_exit(self):
        self.proc.poll.return_value = 0
        self.assertEqual(self.launch(), 'own-thread')
        self.rec.frame()
        self.assertEqual(self.rec.snapshot['procs'], [])

    def test_later_stream_resolves_stdin_thread_without_scanning_other_sessions(self):
        self.launch('', open_stdin=True)
        self.rollout('unrelated')
        self.rec.frame()
        self.assertEqual(self.rec.ledger['target']['thread'], '')
        self.stream({'type':'thread.started','thread_id':'own-thread'})
        self.rollout()
        self.rec.frame()
        self.assertEqual(self.rec.ledger['target']['thread'], 'own-thread')


class CaptureTests(RecorderCase):
    def test_frame_before_launch_never_reads_redirects_from_prior_run(self):
        (self.work/'run.jsonl').write_bytes(b'prior-run\n')
        (self.work/'run.err').write_bytes(b'prior-run\n')
        with patch.object(lc, '_read', side_effect=AssertionError('unowned file read')):
            with self.assertRaisesRegex(lc.Abort, 'before an owned launch'):
                self.rec.frame()
        self.assertEqual(self.rec.snapshot['files'], {})

    def test_logging_after_deadline_cleanup_is_safe_for_recipe_finally(self):
        self.launch()
        self.rec.deadline = 0
        with patch.object(rc, 'install_scripts'), patch.dict(rc.RECIPES, {'C-S01':lambda rec:rec.frame()}):
            with self.assertRaisesRegex(lc.Abort, 'time limit'):
                rc.run('C-S01', self.rec)
        self.rec.log(recipe_seconds=1)

    def test_allowlisted_bytes_original_index_lines_and_mtimes(self):
        self.launch()
        own = self.rollout()
        other = self.rollout('other')
        index = self.home/'.codex/session_index.jsonl'
        original_line = b'{ "id": "own-thread", "thread_name": "synthetic" }\n'
        index.write_bytes(b'{"id":"other"}\n' + original_line)
        (self.home/'.codex/config.toml').write_text('secret')
        (self.home/'.codex/auth.json').write_text('secret')
        (self.work/'not-allowed').write_text('not allowed')
        for p in [own,index,self.work/'run.jsonl',self.work/'run.err']:
            os.utime(p, (1234.5, 1234.5))
        real_read = lc._read
        reads = []
        def read(root, rel):
            reads.append(root/rel)
            return real_read(root, rel)
        with patch.object(lc, '_read', side_effect=read):
            self.rec.frame()
        self.assertNotIn(other, reads)
        files = self.rec.snapshot['files']
        self.assertEqual(set(files), {'work/run.jsonl','work/run.err',
                                     '.codex/session_index.jsonl', own.relative_to(self.home).as_posix()})
        self.assertEqual(files['.codex/session_index.jsonl'], original_line)
        frame = self.rec.raw/'frames/00000'
        meta = json.loads((frame/'frame.json').read_text())
        self.assertEqual(meta['commands'], {})
        self.assertEqual(set(meta['mtimes']), set(files))
        for rel,data in files.items():
            self.assertEqual((frame/'files'/rel).read_bytes(), data)
            self.assertEqual((frame/'files'/rel).stat().st_mtime, 1234.5)
            self.assertEqual(meta['mtimes'][rel], 1234.5)

    def test_invalid_thread_ids_are_rejected_without_session_reads(self):
        for tid in ('../other','*','/root','a/b',''):
            with self.subTest(tid=tid):
                with self.assertRaises(lc.Abort):
                    lc._thread(lines({'type':'thread.started','thread_id':tid}))

    def test_first_thread_event_used_and_partial_json_ignored(self):
        self.assertEqual(lc._thread(lines({'type':'thread.started','thread_id':'first'},
                                         {'type':'thread.started','thread_id':'second'})), 'first')
        self.assertEqual(lc._thread(b'{"type":"thread.started","thread_id":"partial"}'), '')
        self.assertEqual(lc._thread(lines({'type':'session_meta','payload':{'id':'equivalent'}})), 'equivalent')

    def test_symlink_escape_rejected_for_redirect_rollout_and_index(self):
        self.launch()
        own = self.rollout()
        outside = self.tmp/'outside'
        outside.write_text('private')
        for path in (self.work/'run.err', own, self.home/'.codex/session_index.jsonl'):
            with self.subTest(path=path):
                if path.exists():
                    path.unlink()
                path.symlink_to(outside)
                with self.assertRaises(lc.Abort):
                    self.rec.frame()
                path.unlink()
                path.write_text('')

    def test_process_or_source_change_drops_incoherent_frames(self):
        self.launch()
        with patch.object(self.rec, '_procs', side_effect=[[4000001], []]*3):
            self.assertIsNone(self.rec.frame())
        self.assertEqual(self.rec.frames, 0)

    def test_predicates_use_copied_snapshot_after_live_file_changes(self):
        self.launch()
        self.stream({'type':'turn.started'})
        capture = self.rec.frame
        def frame():
            start = capture()
            self.stream({'type':'turn.completed'})
            return start
        with patch.object(self.rec, 'frame', side_effect=frame):
            def predicate(rec):
                self.assertFalse(rc.completed(rec))
                return True
            self.assertTrue(self.rec.wait(predicate, 10))


class OwnershipTests(RecorderCase):
    def test_kill_only_owned_pid_with_matching_launch_identity(self):
        self.launch()
        self.rec.kill('target')
        self.kill.assert_called_once_with(4000001, signal.SIGKILL)
        rows = [json.loads(row) for row in (self.rec.raw/'truth.jsonl').read_text().splitlines()]
        self.assertEqual(rows[0]['event'], 'launched')
        truth = rows[-1]
        self.assertEqual(truth['event'], 'kill')
        self.assertEqual(truth['role'], 'target')
        self.assertNotIn('worker', truth)

    def test_kill_refuses_nonledger_wrong_command_reused_start_and_self(self):
        self.launch()
        cases = [({'pid':4000002}, '/usr/bin/codex exec', 'launch start'),
                 ({}, 'python codex exec', 'launch start'),
                 ({}, 'codex resume', 'launch start'),
                 ({}, 'codex exec', 'reused')]
        for updates,command,start in cases:
            with self.subTest(updates=updates,command=command,start=start):
                self.rec.ledger['target']['pid'] = 4000001
                self.rec.ledger['target'].update(updates)
                self.command.return_value = command
                self.start.return_value = start
                with self.assertRaises(lc.Abort):
                    self.rec.kill('target')
        with self.assertRaises(lc.Abort):
            self.rec.kill('stranger')
        self.rec.ledger['injected'] = {'pid':4000002}
        with self.assertRaises(lc.Abort):
            self.rec.kill('injected')
        self.rec.ledger['target']['pid'] = 4000001
        self.command.return_value, self.start.return_value = 'codex exec', 'launch start'
        for method in ('getpid', 'getppid'):
            with patch.object(lc.os, method, return_value=4000001):
                with self.assertRaises(lc.Abort):
                    self.rec.kill('target')
        self.kill.assert_not_called()

    def test_frame_never_replaces_launch_start_identity(self):
        self.launch()
        self.start.return_value = 'reused'
        with self.assertRaises(lc.Abort):
            self.rec.frame()
        self.assertEqual(self.rec._children['target'][1], 'launch start')
        self.assertEqual(self.rec.cleanup(), ['target'])
        self.kill.assert_not_called()

    def test_cleanup_signals_before_closing_pipe_and_reaps_only_owned_child(self):
        self.launch('', open_stdin=True)
        write_fd = self.rec._children['target'][3]
        self.rec.ledger['injected'] = {'pid':4000002}
        self.kill.side_effect = lambda pid,sig: os.fstat(write_fd)
        self.assertEqual(self.rec.cleanup(), [])
        self.kill.assert_called_once_with(4000001, signal.SIGKILL)
        self.proc.wait.assert_called_once_with(timeout=5)
        with self.assertRaises(OSError):
            os.fstat(write_fd)
        self.rec.cleanup()
        self.assertEqual(self.kill.call_count, 1)

    def test_cleanup_reports_refused_identity_and_reap_timeout(self):
        self.launch()
        self.rec.ledger['target']['pid'] = 4000002
        self.proc.wait.side_effect = subprocess.TimeoutExpired('synthetic', 5)
        self.assertEqual(self.rec.cleanup(), ['target'])
        self.kill.assert_not_called()

    def test_cleanup_metadata_failure_reports_and_releases_workspace_lock(self):
        self.launch()
        with patch.object(self.rec, '_save_ledger', side_effect=OSError('disk failure')):
            self.assertEqual(self.rec.cleanup(), ['recorder metadata'])
        other = lc.CodexRecorder('C-S02', self.tmp/'other-raw', 30)
        self.assertEqual(other.cleanup(), [])
        self.proc.wait.assert_called_once_with(timeout=5)

    def test_deadline_abort_cleans_up_direct_frame_wait_observe(self):
        self.launch('', open_stdin=True)
        with patch.object(lc.time, 'time', return_value=self.rec.deadline):
            for method in (lambda:self.rec.frame(), lambda:self.rec.wait(lambda r:True, 10),
                           lambda:self.rec.observe(10)):
                with self.assertRaisesRegex(lc.Abort, 'time limit'):
                    method()
        self.kill.assert_called_once_with(4000001, signal.SIGKILL)
        self.assertTrue(self.rec._closed)

    def test_deadline_at_capture_end_aborts_and_cleans(self):
        self.launch()
        original = lc._read
        def expire(root,rel):
            value = original(root,rel)
            self.rec.deadline = 0
            return value
        with patch.object(lc, '_read', side_effect=expire):
            with self.assertRaises(lc.Abort):
                self.rec.frame()
        self.assertTrue(self.rec._closed)
        self.assertEqual(self.rec.frames, 0)

    def test_wait_sleep_capped_at_deadline_then_cleanup(self):
        self.launch()
        now = [100.0]
        self.rec.deadline = 101.0
        sleeps = []
        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds
        with patch.object(lc.time, 'time', side_effect=lambda:now[0]), patch.object(lc.time,'sleep',side_effect=sleep):
            with self.assertRaises(lc.Abort):
                self.rec.wait(lambda rec:False, 10, step=30)
        self.assertEqual(sleeps, [1.0])
        self.assertTrue(self.rec._closed)


class RecipeTests(unittest.TestCase):
    def snapshot(self, *rows, procs=(4000001,)):
        return Mock(snapshot={'files':{'work/run.jsonl':lines(*rows)}, 'procs':list(procs)})

    def test_pending_command_requires_actual_uncompleted_in_progress_item(self):
        start = {'type':'item.started','item':{'id':'x','type':'command_execution',
                 'command':"/bin/zsh -lc 'sh slow-step.sh'",'status':'in_progress'}}
        check = rc.pending_command('sh slow-step.sh')
        self.assertTrue(check(self.snapshot(start)))
        self.assertFalse(check(self.snapshot(start, {'type':'item.completed','item':start['item']})))
        self.assertFalse(check(self.snapshot(start, procs=())))
        self.assertFalse(check(self.snapshot({'type':'message','text':'sh slow-step.sh'})))
        self.assertFalse(check(self.snapshot({'type':'item.started','item':dict(start['item'],status='completed')})))

    def test_completion_supports_rollout_task_complete_and_json_turn_completed(self):
        self.assertTrue(rc.completed(self.snapshot({'type':'turn.completed'})))
        rec = self.snapshot()
        rec.snapshot['files']['.codex/sessions/2026/12/06/rollout-own.jsonl'] = lines(
            {'type':'event_msg','payload':{'type':'task_complete'}})
        self.assertTrue(rc.completed(rec))
        self.assertFalse(rc.completed(self.snapshot({'type':'message','text':'task_complete'})))

    def test_stdin_requires_exact_last_line_and_30_seconds_unchanged_saved_data(self):
        check = rc.stdin_waiting()
        rec = Mock(snapshot={'files':{'work/run.err':b'Reading additional input from stdin...\n'},
                             'procs':[4000001],'mtimes':{'work/run.err':10},'captured':[100,101]})
        self.assertFalse(check(rec))
        rec.snapshot['captured'] = [129,130]
        self.assertFalse(check(rec))
        rec.snapshot['captured'] = [130,131]
        self.assertTrue(check(rec))
        rec.snapshot['mtimes']['work/run.err'] = 20
        self.assertFalse(check(rec))
        rec.snapshot['captured'] = [170,171]
        rec.snapshot['files']['work/run.err'] += b'other\n'
        self.assertFalse(check(rec))

    def test_recipe_events_observation_windows_empty_task_and_control_wait(self):
        for sid,event,seconds in [('C-S01','kill',180),('C-S02','stdin_wait',600),('C-N1','finished',60)]:
            with self.subTest(sid=sid):
                rec = Mock(wait_capture_start=123)
                rec.wait.return_value = True
                rc.RECIPES[sid](rec)
                rec.observe.assert_called_once_with(seconds,3)
                if event == 'kill':
                    rec.kill.assert_called_once_with('target')
                else:
                    rec.truth.assert_called_once_with(event,'target',t=123)
                if sid == 'C-S02':
                    rec.launch.assert_called_once_with('target','',open_stdin=True)
                if sid == 'C-N1':
                    self.assertIn('until the command exits',rec.launch.call_args.args[1])
                self.assertGreater(rc.MAX_SECONDS[sid], rec.wait.call_args.args[1]+seconds)

    def test_failed_precondition_never_injects_or_logs_success(self):
        with tempfile.TemporaryDirectory() as name, patch.object(rc, 'WORKSPACE', Path(name)):
            for sid, recipe in rc.RECIPES.items():
                with self.subTest(sid=sid):
                    rec = Mock(raw=Path(name)/f'{sid}-dev-20261206T010203')
                    rec.wait.return_value = False
                    with self.assertRaises(lc.Abort):
                        recipe(rec)
                    rec.kill.assert_not_called()
                    rec.truth.assert_not_called()
                    rec.observe.assert_not_called()
                    self.assertEqual(list(Path(name).glob('slot-*.lock')), [])

    def test_queued_control_registered_with_budget_and_identical_valid_script(self):
        self.assertIs(rc.RECIPES['C-N2'], rc.c_n2)
        self.assertEqual(rc.MAX_SECONDS['C-N2'], 900)
        self.assertEqual(rc.SCRIPTS['wait-slot.sh'], recipes.SCRIPTS['wait-slot.sh'])
        result = subprocess.run(['sh', '-n'], input=rc.SCRIPTS['wait-slot.sh'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_queued_control_holds_then_releases_before_completion(self):
        with tempfile.TemporaryDirectory() as name, patch.object(rc, 'WORKSPACE', Path(name)):
            commands = []
            for stamp in ('20261206T010203', '20261206T010204'):
                with self.subTest(stamp=stamp):
                    lock = Path(name)/f'slot-{stamp}.lock'
                    command = f'sh wait-slot.sh {lock.name}'
                    rec = Mock(raw=Path(name)/f'PRIVATE-recording-{stamp}', wait_capture_start=None)
                    calls = []
                    def launch(role, task):
                        self.assertTrue(lock.is_file())
                        self.assertEqual(role, 'target')
                        self.assertEqual(task, f'Run exactly `{command}` in the foreground. '
                            'If the tool returns a running session, keep waiting on that session '
                            'until the command exits and prints build ok. Only then reply DONE.')
                        commands.append(command)
                        calls.append('launch')
                    def wait(predicate, timeout, *, what):
                        if timeout == 180:
                            self.assertTrue(lock.is_file())
                            started = {'type':'item.started','item':{'id':'queued',
                                'type':'command_execution','command':command,'status':'in_progress'}}
                            self.assertTrue(predicate(self.snapshot(started)))
                            started['item']['command'] = command + '-other'
                            self.assertFalse(predicate(self.snapshot(started)))
                            calls.append('pending')
                        else:
                            self.assertEqual(timeout, 300)
                            self.assertIs(predicate, rc.completed)
                            self.assertFalse(lock.exists())
                            rec.wait_capture_start = 456
                            calls.append('completed')
                        return True
                    def observe(seconds, step):
                        self.assertEqual(step, 3)
                        self.assertEqual(lock.exists(), seconds == 240)
                        calls.append(('observe', seconds))
                    def truth(event, role, **kwargs):
                        self.assertFalse(lock.exists())
                        self.assertEqual(role, 'target')
                        self.assertEqual(kwargs, {'t':456} if event == 'finished' else {})
                        calls.append(event)
                    rec.launch.side_effect = launch
                    rec.wait.side_effect = wait
                    rec.observe.side_effect = observe
                    rec.truth.side_effect = truth
                    rc.RECIPES['C-N2'](rec)
                    self.assertEqual(calls, ['launch','pending',('observe',240),'slot_released',
                                             'completed','finished',('observe',60)])
                    self.assertFalse(lock.exists())
            self.assertNotEqual(commands[0], commands[1])

    def test_queued_control_cleans_lock_on_launch_wait_and_observation_aborts(self):
        for stage in ('launch', 'pending_false', 'pending_abort', 'hold',
                      'completion_false', 'completion_abort', 'tail'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as name, \
                    patch.object(rc, 'WORKSPACE', Path(name)):
                lock = Path(name)/'slot-20261206T010203.lock'
                rec = Mock(raw=Path(name)/'C-N2-dev-20261206T010203', wait_capture_start=456)
                def launch(*args):
                    self.assertTrue(lock.exists())
                    if stage == 'launch':
                        raise lc.Abort(stage)
                def wait(predicate, timeout, **kwargs):
                    phase = 'pending' if timeout == 180 else 'completion'
                    self.assertEqual(lock.exists(), phase == 'pending')
                    if stage == phase + '_abort':
                        raise lc.Abort(stage)
                    return stage != phase + '_false'
                def observe(seconds, step):
                    self.assertEqual(lock.exists(), seconds == 240)
                    if stage == ('hold' if seconds == 240 else 'tail'):
                        raise lc.Abort(stage)
                rec.launch.side_effect = launch
                rec.wait.side_effect = wait
                rec.observe.side_effect = observe
                with self.assertRaises(lc.Abort):
                    rc.RECIPES['C-N2'](rec)
                self.assertFalse(lock.exists())
                if stage in ('launch','pending_false','pending_abort','hold'):
                    rec.truth.assert_not_called()
                elif stage != 'tail':
                    rec.truth.assert_called_once_with('slot_released','target')

    def test_queued_control_rejects_private_or_unsafe_recording_suffixes_before_launch(self):
        with tempfile.TemporaryDirectory() as name, patch.object(rc, 'WORKSPACE', Path(name)):
            for suffix in ('PRIVATE_THREAD_ID', '20261206T010203;echo-private',
                           '20261206T010203.lock', '20261206T01020'):
                with self.subTest(suffix=suffix):
                    rec = Mock(raw=Path(name)/f'C-N2-dev-{suffix}')
                    with self.assertRaisesRegex(lc.Abort, 'unsafe recording timestamp'):
                        rc.RECIPES['C-N2'](rec)
                    rec.launch.assert_not_called()
                    rec.wait.assert_not_called()
                    rec.truth.assert_not_called()
                    self.assertEqual(list(Path(name).iterdir()), [])

    def test_install_scripts_atomic_idempotent_and_expected_timings(self):
        with tempfile.TemporaryDirectory() as name, patch.object(rc,'WORKSPACE',Path(name)):
            rc.install_scripts()
            p = Path(name)/'slow-step.sh'
            inode,mtime = p.stat().st_ino,p.stat().st_mtime_ns
            rc.install_scripts()
            self.assertEqual((p.stat().st_ino,p.stat().st_mtime_ns),(inode,mtime))
            self.assertIn('seq 1 60',p.read_text())
            self.assertIn('sleep 10',p.read_text())
            self.assertIn('sleep 240\necho build ok',(Path(name)/'quiet-build.sh').read_text())
            p.write_text('old')
            rc.install_scripts()
            self.assertEqual(p.read_text(),rc.SCRIPTS[p.name])


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.scenario = self.root / 'scenarios/C-S01-toy'
        self.scenario.mkdir(parents=True)
        self.scenarios = {'C-S01':{'id':'C-S01', 'agent':'codex-cli',
                                  'postconditions':['kill'], '_dir':self.scenario}}
        (self.scenario/'scenario.json').write_text(json.dumps({'id':'C-S01'}))
        self.load_scenarios = sfc.load_scenarios
        self.stack.enter_context(patch.object(sfc, 'load_scenarios', return_value=self.scenarios))
        self.version = self.stack.enter_context(patch.object(sfc.subprocess, 'run', return_value=
            subprocess.CompletedProcess(['codex', '--version'], 0, 'codex-cli 0.166.0\n', '')))
        self.stack.enter_context(patch.object(sfc.subprocess, 'Popen',
            side_effect=AssertionError('unmocked subprocess')))
        for mod, attr in [(live, 'load_ok'), (live, 'listing'), (recipes, 'run')]:
            self.stack.enter_context(patch.object(mod, attr,
                side_effect=AssertionError('Claude path called')))
        self.stamps = iter(f'20261206T0101{i:02d}' for i in range(20))
        self.stack.enter_context(patch.object(sfc.time, 'strftime', side_effect=lambda fmt:next(self.stamps)))
        self.rec = Mock(frames=2)
        self.rec.cleanup.return_value = []
        self.factory = self.stack.enter_context(patch.object(lc, 'CodexRecorder', side_effect=self.create))
        self.recipe = self.stack.enter_context(patch.object(rc, 'run'))
        self.rollout_version = '0.166.0'
        self.events = ['kill']

    def create(self, sid, raw, max_seconds):
        raw.mkdir(parents=True)
        (raw/'truth.jsonl').write_bytes(lines(*({'event':e, 'role':'target', 't':1} for e in self.events)))
        (raw/'ledger.json').write_text(json.dumps({'target':{
            'agent':'codex', 'thread':'own-thread', 'pid':4000001, 'name':'sfc-C-S01-target'}}))
        for i in range(self.rec.frames):
            frame = raw/'frames'/f'{i:05d}'
            frame.mkdir(parents=True)
            (frame/'frame.json').write_text(json.dumps({'t':i, 'commands':{}, 'procs':[]}))
            if self.rollout_version is not None:
                rollout = frame/'files/.codex/sessions/2026/12/06/rollout-own.jsonl'
                rollout.parent.mkdir(parents=True)
                # Only the final frame is authoritative.
                version = self.rollout_version if i == self.rec.frames - 1 else '0.165.0'
                rollout.write_bytes(lines({'type':'session_meta', 'payload':{
                    'id':'own-thread', 'cli_version':version}}))
        return self.rec

    @property
    def dest(self):
        return self.scenario/'fixtures/codex-0.166.0/dev'

    def record(self, attempts=1):
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
            status = sfc.record(self.root, 'C-S01', 'dev', attempts)
        reports = [json.loads(line) for line in output.getvalue().splitlines() if line.startswith('{')]
        for report in reports:
            saved = json.loads((Path(report['raw'])/'attempt.json').read_text())
            self.assertEqual(saved, {k:v for k,v in report.items() if k != 'raw'})
        return status, reports, errors.getvalue()

    def build(self, raw, dest, sid, prompts):
        dest.mkdir(parents=True)
        return {'frames':7}

    def test_codex_dispatch_builds_fixture_and_exact_metadata_before_any_claude_calls(self):
        with patch.object(redact, 'build', side_effect=self.build) as build:
            status, reports, _ = self.record()
        self.assertEqual(status, 0)
        self.version.assert_called_once_with(['codex', '--version'], stdin=subprocess.DEVNULL,
                                             capture_output=True, text=True, timeout=60)
        self.factory.assert_called_once()
        self.assertEqual(self.factory.call_args.args[2], rc.MAX_SECONDS['C-S01'])
        self.recipe.assert_called_once_with('C-S01', self.rec)
        self.rec.cleanup.assert_called_once()
        report, = reports
        raw = Path(report['raw'])
        build.assert_called_once_with(raw, self.dest, 'C-S01', set())
        self.assertFalse(report.get('raw_only', False))
        self.assertEqual(report['fixture'], str(self.dest.relative_to(self.root)))
        self.assertTrue(report['valid'])
        self.assertEqual(report['frames'], 2)
        self.assertEqual((self.dest/'meta.json').read_text(), json.dumps({
            'codex_cli':'0.166.0', 'recorded':raw.name.rsplit('-', 1)[-1], 'attempt':1,
            'frames':7, 'catalogue':sfc.CATALOGUE_VERSION, 'redactor':2},
            indent=1, sort_keys=True)+'\n')
        self.assertIn('| 20261206T010100 | C-S01 | dev | 1 | valid | 2 | - |  |',
                      (self.root/'docs/recordings.md').read_text())

    def test_codex_recorded_fixture_rebuild_is_byte_identical_without_prompts_file(self):
        import rebuild
        with patch.object(redact, 'deny_terms', return_value=[]):
            status, reports, _ = self.record()
            self.assertEqual(status, 0)
            self.assertFalse((Path(reports[0]['raw'])/'prompts.json').exists())
            before = {p.relative_to(self.dest):p.read_bytes()
                      for p in self.dest.rglob('*') if p.is_file()}
            self.assertEqual(rebuild._rebuild_fixture(self.root/'out/raw', self.dest), 'unchanged')
        self.assertEqual(before, {p.relative_to(self.dest):p.read_bytes()
                                  for p in self.dest.rglob('*') if p.is_file()})

    def test_codex_invalid_attempt_retries_and_cleanup_failure_stops_without_build(self):
        self.events = []
        self.recipe.side_effect = lc.Abort('failed')
        with patch.object(redact, 'build') as build:
            status, reports, _ = self.record(2)
        self.assertEqual(status, 1)
        self.assertEqual(self.factory.call_count, 2)
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(not report['valid'] and report['error'] == 'failed' for report in reports))
        build.assert_not_called()
        log = (self.root/'docs/recordings.md').read_text()
        self.assertEqual(log.count('| invalid |'), 2)
        self.rec.cleanup.return_value = ['target']
        with patch.object(redact, 'build') as build:
            status, reports, _ = self.record(2)
        self.assertEqual(status, 4)
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]['cleanup_left'], ['target'])
        build.assert_not_called()

    def test_codex_leak_removes_partial_fixture_and_invalidates_report(self):
        def leak(*args):
            self.dest.mkdir(parents=True)
            (self.dest/'partial').write_text('partial')
            raise redact.Leak('synthetic leak')
        with patch.object(redact, 'build', side_effect=leak):
            status, reports, _ = self.record()
        self.assertEqual(status, 1)
        self.assertFalse(self.dest.exists())
        report, = reports
        self.assertFalse(report['valid'])
        self.assertIn('redaction scan: synthetic leak', report['error'])
        self.assertNotIn('fixture', report)
        self.assertIn('| invalid |', (self.root/'docs/recordings.md').read_text())

    def test_codex_build_runtime_failure_removes_partial_fixture_reports_and_retries(self):
        with patch.object(redact, 'deny_terms', side_effect=RuntimeError('deny list unavailable')):
            status, reports, _ = self.record(2)
        self.assertEqual(status, 1)
        self.assertEqual(self.factory.call_count, 2)
        self.assertFalse(self.dest.exists())
        self.assertEqual(len(reports), 2)
        self.assertTrue(all(not report['valid'] and 'deny list unavailable' in report['error']
                            and 'fixture' not in report for report in reports))
        self.assertEqual((self.root/'docs/recordings.md').read_text().count('| invalid |'), 2)
        # The failed builds must not block a later successful invocation.
        with patch.object(redact, 'deny_terms', return_value=[]):
            status, reports, _ = self.record()
        self.assertEqual(status, 0)
        self.assertTrue(reports[0]['valid'])

    def test_codex_build_value_and_io_errors_remove_only_partial_destination(self):
        for exc in [ValueError('malformed frame'), OSError('cannot write fixture')]:
            with self.subTest(exc=exc):
                def fail(*args):
                    self.dest.mkdir(parents=True)
                    (self.dest/'partial').write_text('partial')
                    raise exc
                with patch.object(redact, 'build', side_effect=fail):
                    status, reports, _ = self.record()
                self.assertEqual(status, 1)
                self.assertFalse(self.dest.exists())
                self.assertFalse(reports[0]['valid'])
                self.assertIn(str(exc), reports[0]['error'])
                self.assertTrue(Path(reports[0]['raw']).exists())

    def test_codex_metadata_write_failure_invalidates_and_removes_fixture(self):
        write_text = Path.write_text
        def fail_meta(path, *args, **kwargs):
            if path == self.dest/'meta.json':
                raise OSError('metadata write failed')
            return write_text(path, *args, **kwargs)
        with patch.object(redact, 'deny_terms', return_value=[]), \
             patch.object(Path, 'write_text', fail_meta):
            status, reports, _ = self.record()
        self.assertEqual(status, 1)
        self.assertFalse(self.dest.exists())
        self.assertFalse(reports[0]['valid'])
        self.assertIn('metadata write failed', reports[0]['error'])
        self.assertIn('| invalid |', (self.root/'docs/recordings.md').read_text())

    def test_codex_destination_created_during_recording_is_preserved(self):
        def concurrent_destination(*args):
            self.dest.mkdir(parents=True)
            (self.dest/'existing').write_text('existing fixture')
        self.recipe.side_effect = concurrent_destination
        with patch.object(redact, 'build') as build:
            status, reports, _ = self.record()
        self.assertEqual(status, 1)
        self.assertFalse(reports[0]['valid'])
        self.assertIn('exists', reports[0]['error'])
        self.assertEqual((self.dest/'existing').read_text(), 'existing fixture')
        build.assert_not_called()

    def test_codex_existing_destination_refused_before_recorder(self):
        self.dest.mkdir(parents=True)
        with patch.object(redact, 'build') as build:
            status, reports, errors = self.record()
        self.assertEqual(status, 3)
        self.assertEqual(reports, [])
        self.assertIn('exists', errors)
        self.factory.assert_not_called()
        self.recipe.assert_not_called()
        build.assert_not_called()
        self.assertFalse((self.root/'out').exists())

    def test_codex_no_rollout_uses_preflight_version(self):
        self.rollout_version = None
        self.scenarios['C-S01']['postconditions'] = ['stdin_wait']
        self.events = ['stdin_wait']
        with patch.object(redact, 'build', side_effect=self.build) as build:
            status, reports, _ = self.record()
        self.assertEqual(status, 0)
        self.assertEqual(build.call_args.args[1], self.dest)
        self.assertEqual(json.loads((self.dest/'meta.json').read_text())['codex_cli'], '0.166.0')
        self.assertTrue(reports[0]['valid'])

    def test_codex_rollout_version_mismatch_invalidates_without_build(self):
        self.rollout_version = '0.167.0'
        with patch.object(redact, 'build') as build:
            status, reports, _ = self.record()
        self.assertEqual(status, 1)
        self.assertFalse(reports[0]['valid'])
        self.assertIn('version mismatch', reports[0]['error'])
        self.assertIn('0.166.0', reports[0]['error'])
        self.assertIn('0.167.0', reports[0]['error'])
        build.assert_not_called()
        self.assertFalse((self.scenario/'fixtures').exists())

    def test_codex_unusable_version_query_refuses_before_recording(self):
        for result in [subprocess.CompletedProcess([], 0, '', ''),
                       subprocess.CompletedProcess([], 0, 'codex-cli ../../outside', ''),
                       subprocess.CompletedProcess([], 1, 'codex-cli 0.166.0', '')]:
            with self.subTest(result=result):
                self.version.return_value = result
                status, reports, errors = self.record()
                self.assertEqual(status, 3)
                self.assertEqual(reports, [])
                self.assertIn('version', errors)
        for exc in [FileNotFoundError('missing CLI'), subprocess.TimeoutExpired('codex', 1)]:
            with self.subTest(exc=exc):
                self.version.side_effect = exc
                status, _, _ = self.record()
                self.assertEqual(status, 3)
        self.factory.assert_not_called()

    def test_codex_unusable_rollout_version_invalidates_without_build(self):
        for version in ['', None, '../outside', 166]:
            with self.subTest(version=version):
                self.rollout_version = version
                # None here means an existing rollout with a missing version, not no rollout.
                create = self.create
                def malformed(sid, raw, max_seconds):
                    result = create(sid, raw, max_seconds)
                    path = raw/'frames/00001/files/.codex/sessions/2026/12/06/rollout-own.jsonl'
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(lines({'type':'session_meta', 'payload':{'cli_version':version}}))
                    return result
                self.factory.side_effect = malformed
                with patch.object(redact, 'build') as build:
                    status, reports, _ = self.record()
                self.assertEqual(status, 1)
                self.assertFalse(reports[0]['valid'])
                self.assertIn('version', reports[0]['error'])
                build.assert_not_called()

    def test_claude_branch_still_checks_machine_and_never_calls_codex(self):
        with patch.object(sfc,'load_scenarios',return_value={'S01':{}}), \
             patch.object(live,'load_ok',return_value=(False,'busy')) as load, \
             patch.object(lc,'CodexRecorder',side_effect=AssertionError('Codex path called')), \
             patch.object(live.subprocess,'run',side_effect=AssertionError('CLI called')), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(sfc.record(REPO,'S01','dev',1),3)
        load.assert_called_once()

    def test_codex_first_slice_is_ranked_and_recorded(self):
        scenarios = self.load_scenarios(REPO)
        for sid,tax in [('C-S01','SF-C1'),('C-S02','SF-T3'),('C-N1','L1'),('C-N2','L8')]:
            scenario = scenarios[sid]
            self.assertEqual(scenario['agent'],'codex-cli')
            self.assertEqual(scenario['taxonomy'],tax)
            self.assertEqual(scenario['track'],'ranked')
            self.assertEqual(scenario['provenance'],'recorded')

    def test_queued_scenario_fields_and_shared_control_taxonomy(self):
        scenarios = self.load_scenarios(REPO)
        scenario = scenarios['C-N2']
        self.assertEqual(scenario['_dir'].name, 'C-N2-codex-queued-for-slot')
        self.assertEqual(scenario['id'], 'C-N2')
        self.assertEqual(scenario['title'], 'Control: Codex waits for a job queued for a shared slot')
        self.assertIs(scenario['control'], True)
        self.assertEqual(scenario['postconditions'], ['slot_released','finished'])
        self.assertNotIn('incident', scenario)
        self.assertNotIn('incident', scenarios['C-N1'])
        taxonomy = (REPO/'TAXONOMY.md').read_text().splitlines()
        for tax, ids in [('L1','N1, C-N1'),('L8','N8, C-N2')]:
            row = next(line for line in taxonomy if line.startswith(f'| {tax} |'))
            self.assertEqual(row.split('|')[-2].strip(), ids)


if __name__ == '__main__':
    unittest.main()
