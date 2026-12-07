"""Regression coverage for review findings 1, 15, 16 and 17. No live processes."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / 'runner'))
import sfc
import ci_checks

# The public copy keeps only the CI adapter (0.5.3); the local-only ones share its detect script.
AP_NAMES = [name for name in ('agent-postmortem-candidate', 'agent-postmortem-dev', 'agent-postmortem-0.5.3')
            if (REPO / 'adapters/detectors' / name / 'detect').exists()]
assert 'agent-postmortem-0.5.3' in AP_NAMES, 'the public agent-postmortem adapter is missing'
VALID = json.dumps({'systemMessage': 'WORKER toy (a1b2c3d4) failed 1s ago'}) + '\n'


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='.review-test-', dir=REPO)
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def put(self, rel, text='x'):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path


class IsolationTests(TempCase):
    def test_main_checkout_and_sibling_worktrees_hidden_before_replay_binds(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                base = self.root / str(nested)
                main = base / 'main'
                common = main / '.git'
                gitdir = common / 'worktrees' / 'fixture'
                gitdir.mkdir(parents=True)
                (gitdir / 'commondir').write_text('../..\n')
                root = main / '.claude/worktrees/fixture' if nested else base / 'catalogue'
                root.mkdir(parents=True)
                (root / '.git').write_text(f'gitdir: {gitdir}\n')
                here = root / 'runner'
                adapter = root / 'adapters/detectors/toy'
                tmp = root / 'run'
                detect = [str(adapter / 'detect'), '--world', str(tmp / 'world')]
                with mock.patch.object(sfc, 'ROOT', root), mock.patch.object(sfc, 'HERE', here):
                    argv = sfc._isolated(detect, adapter, tmp)
                masks = [(i, Path(argv[i + 1])) for i, arg in enumerate(argv) if arg == '--tmpfs']
                restore = argv.index('--ro-bind', 2)  # after the initial host-root mount
                self.assertTrue(all(i < restore for i, _ in masks))
                for protected in (main, root, common,
                                  main / 'scenarios/toy/fixtures/eval/truth.jsonl',
                                  main / '.claude/worktrees/other/scenarios/toy/fixtures/eval/truth.jsonl'):
                    self.assertTrue(any(protected.is_relative_to(path) for _, path in masks),
                                    f'{protected} is exposed')
                self.assertEqual(argv[restore:], [
                    '--ro-bind', str(here / 'shim'), str(here / 'shim'),
                    '--ro-bind', str(here / 'clockshim'), str(here / 'clockshim'),
                    '--ro-bind', str(adapter), str(adapter), '--bind', str(tmp), str(tmp),
                    *detect])

    def test_whole_catalogue_and_external_common_git_hidden_before_restores(self):
        root = self.root / 'catalogue'
        root.mkdir()
        common = self.root / 'main-checkout/.git'
        gitdir = common / 'worktrees' / 'fixture'
        gitdir.mkdir(parents=True)
        (gitdir / 'commondir').write_text('../..\n')
        (root / '.git').write_text('gitdir: ../main-checkout/.git/worktrees/fixture\n')
        here = root / 'runner'
        adapter = root / 'adapters/detectors/toy'
        tmp = root / 'run'
        with mock.patch.object(sfc, 'ROOT', root), mock.patch.object(sfc, 'HERE', here):
            argv = sfc._isolated(['detect'], adapter, tmp)
        mounts = [(argv[i], argv[i + 1]) for i in range(len(argv) - 1)]
        self.assertIn(('--tmpfs', str(root)), mounts)
        self.assertIn(('--tmpfs', str(common.parent)), mounts)
        hidden_end = max(i for i, x in enumerate(argv) if x == '--tmpfs')
        restore = argv.index('--ro-bind', argv.index('--ro-bind') + 1)
        self.assertLess(hidden_end, restore)
        self.assertNotIn(str(root / 'scenarios'), argv)
        self.assertNotIn(str(root / 'results'), argv)
        self.assertEqual(argv.count('--ro-bind'), 4)

    def test_custom_catalogue_root_and_runner_root_are_hidden(self):
        root = self.root / 'custom'
        root.mkdir()
        with mock.patch.object(sfc, 'ROOT', self.root / 'code'), mock.patch.object(sfc, 'HERE', self.root / 'code/runner'):
            argv = sfc._isolated(['detect'], root / 'adapter', root / 'tmp', root=root)
        mounts = [(argv[i], argv[i + 1]) for i in range(len(argv) - 1)]
        self.assertIn(('--tmpfs', str(root)), mounts)
        self.assertIn(('--tmpfs', str(self.root / 'code')), mounts)

    def test_normal_checkout_and_absolute_gitdir(self):
        root = self.root / 'catalogue'
        (root / '.git').mkdir(parents=True)
        with mock.patch.object(sfc, 'ROOT', root), mock.patch.object(sfc, 'HERE', root / 'runner'):
            argv = sfc._isolated(['detect'], root / 'adapter', root / 'tmp')
            self.assertEqual(argv.count('--tmpfs'), 1)
            (root / '.git').rmdir()
            common = self.root / 'main-checkout/.git'
            common.mkdir(parents=True)
            (root / '.git').write_text(f'gitdir: {common}\n')
            argv = sfc._isolated(['detect'], root / 'adapter', root / 'tmp')
        mounts = list(zip(argv, argv[1:]))
        self.assertIn(('--tmpfs', str(common.parent)), mounts)


class AdapterTests(TempCase):
    def invoke(self, name, outcome=None, transcripts=True, cli=True):
        world = self.root / 'world'
        state = self.root / 'state'
        state.mkdir(exist_ok=True)
        if transcripts:
            self.put('world/.claude/projects/p/session.jsonl', '{}')
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = ['detect', '--world', str(world), '--now', '1000', '--state', str(state)]
        with mock.patch.object(sys, 'argv', argv), mock.patch('subprocess.run', side_effect=outcome if isinstance(outcome, BaseException) else None, return_value=outcome), mock.patch.object(Path, 'is_file', return_value=cli), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                runpy.run_path(str(REPO / 'adapters/detectors' / name / 'detect'), run_name='__main__')
                code = 0
            except SystemExit as exc:
                code = exc.code or 0
        return code, [json.loads(x) for x in stdout.getvalue().splitlines()], stderr.getvalue()

    def test_ap_missing_cli_errors_even_without_transcripts(self):
        for name in AP_NAMES:
            with self.subTest(name=name):
                code, events, error = self.invoke(name, transcripts=False, cli=False)
                self.assertEqual(code, 2)
                self.assertTrue(error)
                self.assertEqual(events, [])

    def test_ap_failures_preserve_valid_output(self):
        cases = [subprocess.CompletedProcess([], 1, VALID, 'failed'),
                 subprocess.CompletedProcess([], 0, VALID + 'not-json\n', ''),
                 subprocess.TimeoutExpired('hook', 15, output=VALID.encode()),
                 OSError('cannot execute')]
        for name in AP_NAMES:
            for case in cases:
                with self.subTest(name=name, case=repr(case)):
                    code, events, _ = self.invoke(name, case)
                    self.assertEqual(code, 1)
                    self.assertEqual(len(events), 0 if isinstance(case, OSError) else 1)

    def test_ap_whitespace_lines_are_errors_but_empty_stdout_succeeds(self):
        for name in AP_NAMES:
            for text in ['\n', '   \n', VALID + '\n']:
                with self.subTest(name=name, stdout=repr(text)):
                    code, events, _ = self.invoke(name, subprocess.CompletedProcess([], 0, text, ''))
                    self.assertEqual(code, 1)
                    self.assertEqual(len(events), 1 if text.startswith(VALID) else 0)
            self.assertEqual(self.invoke(name, subprocess.CompletedProcess([], 0, '', ''))[0], 0)

    def test_ap_id_shaped_parenthesis_in_name_does_not_supply_worker_or_status(self):
        for name in AP_NAMES:
            translate = runpy.run_path(str(REPO / 'adapters/detectors' / name / 'detect'))['translate']
            events = list(translate('WORKER toy (deadbeef) failed 1s ago (a1b2c3d4) finished 2s ago'))
            self.assertEqual([(e['worker'], e['state']) for e in events], [('a1b2c3d4', 'done')])

    def test_ap_success_empty_output_and_identical_wrappers(self):
        for name in AP_NAMES:
            self.assertEqual(self.invoke(name, subprocess.CompletedProcess([], 0, '', ''))[0], 0)
        self.assertEqual(len({(REPO / 'adapters/detectors' / n / 'detect').read_bytes() for n in AP_NAMES}), 1)

    def test_baselines_propagate_command_and_json_failures(self):
        cases = [subprocess.CompletedProcess([], 1, '[]', ''),
                 subprocess.CompletedProcess([], 0, 'bad-json', ''),
                 subprocess.CompletedProcess([], 0, '{}', ''),
                 subprocess.TimeoutExpired('claude', 15), FileNotFoundError('claude')]
        for name in ['claude-agents-state', 'reference-poller']:
            for case in cases:
                with self.subTest(name=name, case=repr(case)):
                    self.assertEqual(self.invoke(name, case)[0], 1)

    def test_job_reader_parse_failures_preserve_other_events(self):
        self.put('world/.claude/jobs/bad/state.json', '{')
        self.put('world/.claude/jobs/list/state.json', '[]')
        self.put('world/.claude/jobs/good/state.json', '{"state":"crashed"}')
        code, events, _ = self.invoke('job-file-reader')
        self.assertEqual(code, 1)
        self.assertEqual([e['worker'] for e in events], ['good'])

    def test_ap_translation_ignores_names_and_api_errors(self):
        for name in AP_NAMES:
            mod = runpy.run_path(str(REPO / 'adapters/detectors' / name / 'detect'))
            translate = mod['translate']
            for phrase in ['failed 1s ago', 'is gone: its job was removed', 'blocked 30s: waiting for an answer']:
                events = list(translate(f'WORKER {phrase} (a1b2c3d4) finished 2s ago'))
                self.assertEqual([e['state'] for e in events], ['done'])
            self.assertEqual(list(translate('WORKER toy (a1b2c3d4) blocked 30s: stopped on an API error')), [])
            event = list(translate('WORKER claude logs deadbeef (a1b2c3d4) failed 1s ago'))[0]
            self.assertNotIn('next', event)
            event = list(translate('WORKER toy (a1b2c3d4) failed 1s ago; claude logs a1b2c3d4'))[0]
            self.assertEqual(event['next'], 'claude logs a1b2c3d4')
            for status, state in [('failed 1s ago', 'crashed'), ('was stopped 1s ago before it finished', 'stopped'), ('blocked 30s: waiting for an answer', 'blocked_question')]:
                self.assertEqual([e['state'] for e in translate(f'WORKER toy (a1b2c3d4) {status}')], [state])


class BundleTests(TempCase):
    def populate(self):
        files = ['scenarios/S/scenario.json', 'scenarios/S/fixtures/v/eval/frames.jsonl',
                 'scenarios/S/fixtures/v/eval/blobs/deep/value', 'runner/sfc.py', 'runner/scoring.py',
                 'runner/shim/claude', 'runner/clockshim/sitecustomize.py',
                 'adapters/detectors/toy/detect', 'adapters/detectors/toy/adapter.json',
                 'adapters/detectors/toy/requirements.txt', 'adapters/detectors/toy/install.sh']
        for rel in files:
            self.put(rel)
        for rel in ['scenarios/S/fixtures/v/dev/frames.jsonl', 'runner/__pycache__/sfc.pyc',
                    'runner/clockshim/__pycache__/sitecustomize.pyc', 'README.md']:
            self.put(rel)
        return files

    def freeze(self):
        with mock.patch.object(ci_checks, 'ROOT', self.root), mock.patch('subprocess.run') as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ci_checks.main(['--freeze']), 0)
            run.assert_not_called()

    def test_freeze_is_deterministic_and_covers_behavior_inputs(self):
        files = self.populate()
        self.freeze()
        first = (self.root / 'BUNDLE.json').read_bytes()
        self.assertEqual(set(json.loads(first)), set(files))
        for rel, digest in json.loads(first).items():
            self.assertEqual(digest, hashlib.sha256((self.root / rel).read_bytes()).hexdigest())
        self.freeze()
        self.assertEqual((self.root / 'BUNDLE.json').read_bytes(), first)

    def test_freeze_includes_eval_files_even_in_cache_named_directory(self):
        self.populate()
        fixture = 'scenarios/S/fixtures/v/eval/blobs/__pycache__/fixture'
        self.put(fixture)
        self.freeze()
        self.assertIn(fixture, json.loads((self.root / 'BUNDLE.json').read_text()))

    def test_results_symlink_requires_bundle_for_default_nested_and_alias_outputs(self):
        self.populate()
        target = self.root / 'actual-results'
        target.mkdir()
        (self.root / 'results').symlink_to(target, target_is_directory=True)
        escaped = self.root / 'escaped-results'
        escaped.mkdir()
        (target / 'escaped').symlink_to(escaped, target_is_directory=True)
        for extra in [(), ('--out', str(self.root / 'results/custom')),
                      ('--out', str(target / 'custom')),
                      ('--out', str(self.root / 'results/escaped'))]:
            with self.subTest(extra=extra):
                code, _, score, _ = self.score(*extra)
                self.assertNotEqual(code, 0)
                score.assert_not_called()
                self.assertEqual(list(target.iterdir()), [target / 'escaped'])
                self.assertEqual(list(escaped.iterdir()), [])
        self.assertEqual(self.score('--unfrozen')[0], 0)

    def test_manifest_fail_closed_and_changed_deleted_inputs_are_named(self):
        self.populate()
        for invalid in [None, '{}', '[]', '{', '{"../escape":"' + 'a' * 64 + '"}', '{"runner/sfc.py":"bad"}']:
            if invalid is not None:
                self.put('BUNDLE.json', invalid)
            ok, messages = ci_checks.validate_bundle(self.root)
            self.assertFalse(ok)
            self.assertTrue(messages)
        self.freeze()
        self.put('runner/sfc.py', 'changed')
        (self.root / 'runner/scoring.py').unlink()
        ok, messages = ci_checks.validate_bundle(self.root)
        self.assertFalse(ok)
        self.assertTrue(any('runner/sfc.py' in x for x in messages))
        self.assertTrue(any('runner/scoring.py' in x for x in messages))

    def test_local_only_adapter_stays_outside_the_bundle_so_the_public_copy_can_drop_it(self):
        # scripts/export-public.sh removes adapters with "ci": false; the frozen bundle must
        # still match in that copy. An unreadable adapter.json fails closed (stays frozen).
        files = self.populate()
        self.put('adapters/detectors/local/detect')
        self.put('adapters/detectors/local/install.sh')
        self.put('adapters/detectors/local/adapter.json',
                 json.dumps({'name': 'x', 'version': '1', 'ci': False}))
        self.freeze()
        self.assertEqual(set(json.loads((self.root / 'BUNDLE.json').read_text())), set(files))
        for rel in ('detect', 'install.sh', 'adapter.json'):
            (self.root / 'adapters/detectors/local' / rel).unlink()
        ok, messages = ci_checks.validate_bundle(self.root)
        self.assertTrue(ok, messages)

    def test_new_adapter_is_allowed_and_reported(self):
        self.populate()
        self.freeze()
        self.put('adapters/detectors/new/detect')
        ok, messages = ci_checks.validate_bundle(self.root)
        self.assertTrue(ok)
        self.assertTrue(any('adapters/detectors/new/detect' in x for x in messages))

    def score(self, *extra):
        result = {'detector': 'toy', 'version': '1', 'row': None, 'runs': {}}
        output = io.StringIO()
        with mock.patch.object(sfc, 'score_detector', return_value=result) as score, contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = sfc.main(['--root', str(self.root), 'score', '--detector', 'toy', *extra])
        return code, result, score, output.getvalue()

    def test_official_score_requires_matching_bundle_before_replay_or_writes(self):
        self.populate()
        for extra in [(), ('--out', str(self.root / 'results/custom'))]:
            code, _, score, _ = self.score(*extra)
            self.assertNotEqual(code, 0)
            score.assert_not_called()
            self.assertFalse((self.root / 'results').exists())
        self.freeze()
        for rel, change in [('runner/sfc.py', 'changed'), ('runner/scoring.py', None)]:
            if change is None:
                (self.root / rel).unlink()
            else:
                self.put(rel, change)
            code, _, score, diagnostic = self.score()
            self.assertNotEqual(code, 0)
            self.assertIn(rel, diagnostic)
            score.assert_not_called()
            self.assertFalse((self.root / 'results').exists())

    def test_frozen_score_accepts_additions_and_writes(self):
        self.populate()
        self.freeze()
        self.put('adapters/detectors/new/detect')
        code, result, score, text = self.score()
        self.assertEqual(code, 0)
        score.assert_called_once()
        self.assertFalse(result.get('unfrozen', False))
        self.assertIn('adapters/detectors/new/detect', text)
        self.assertTrue((self.root / 'results/toy/1.json').is_file())

    def test_development_results_are_marked_and_board_refuses_unfrozen(self):
        self.populate()
        for extra in [('--unfrozen',), ('--stdout',), ('--out', str(self.root / 'development'))]:
            code, result, _, _ = self.score(*extra)
            self.assertEqual(code, 0)
            self.assertIs(result.get('unfrozen'), True)
        board = self.put('results/scoreboard.md', 'keep me')
        with contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertNotEqual(sfc.main(['--root', str(self.root), 'board']), 0)
        self.assertIn('unfrozen', error.getvalue())
        self.assertEqual(board.read_text(), 'keep me')
        self.freeze()
        self.assertEqual(self.score('--unfrozen')[1].get('unfrozen'), True)


if __name__ == '__main__':
    unittest.main()
