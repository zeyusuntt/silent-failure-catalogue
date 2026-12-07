"""Agent ownership and scoreboard regressions, using temporary worlds and mocked replay."""
import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / 'runner'))
import scoring
import sfc

readme = runpy.run_path(str(REPO / 'scripts/readme_board.py'))


class AgentScoringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.adapter = self.root / 'adapters/detectors/toy/adapter.json'
        self.adapter.parent.mkdir(parents=True)
        self.adapter.write_text('{"name":"toy","version":"1"}')
        for sid, agent, control, track in (
                ('S', None, False, 'ranked'), ('N', None, True, 'ranked'),
                ('C-S', 'codex-cli', False, 'ranked'), ('C-N', 'codex-cli', True, 'ranked'),
                ('X', 'codex-cli', True, 'conformance')):
            folder = self.root / 'scenarios' / sid
            folder.mkdir(parents=True)
            scenario = {'id': sid, 'control': control, 'track': track,
                        'expect': {'worker':'target','accept':['crashed'],'from':'kill','deadline_s':60}}
            if agent:
                scenario['agent'] = agent
            (folder / 'scenario.json').write_text(json.dumps(scenario))
        self.fx = SimpleNamespace(frames=[SimpleNamespace(t=0), SimpleNamespace(t=10)],
                                  truth=[{'t':5,'event':'kill'}], roles={'target':{'ids':['worker']}})

    def score(self, agents=None, only=None):
        meta = {'name':'toy','version':'1'}
        if agents is not None:
            meta['agents'] = agents
        self.adapter.write_text(json.dumps(meta))
        with patch.object(sfc, 'fixture_dirs', side_effect=lambda s, r: [s['_dir'] / 'fixture']) as dirs, \
             patch.object(sfc.fixture_mod, 'load', return_value=self.fx) as loader, \
             patch.object(sfc, 'replay', return_value={'events':[{'t':6,'worker':'worker','state':'crashed'}], 'errors':[]}) as replay:
            result = sfc.score_detector(self.root, 'toy', only, 'eval')
        return result, dirs, loader, replay

    def test_defaults_and_unsupported_before_discovery_even_unselected_conformance(self):
        result, dirs, loader, replay = self.score(only=['N'])
        self.assertEqual(sfc.load_scenarios(self.root)['S']['agent'], 'claude-code')
        self.assertEqual(result['agents'], ['claude-code'])
        self.assertEqual([call.args[0]['id'] for call in dirs.call_args_list], ['N'])
        self.assertEqual(loader.call_count, 1)
        self.assertEqual(replay.call_count, 1)
        for sid in ('C-S', 'C-N', 'X'):
            self.assertEqual(result['runs'][sid]['verdict'], 'not_applicable')
            self.assertEqual(result['runs'][sid]['agent'], 'codex-cli')
        self.assertEqual(result['row']['missing_scenarios'], 1)
        self.assertEqual((result['row']['scenarios'], result['row']['controls']), (1, 1))

    def test_unsupported_duplicate_fixtures_never_loaded_or_replayed(self):
        for sid in ('C-S', 'C-N', 'X'):
            for version in ('a', 'b'):
                path = self.root / 'scenarios' / sid / 'fixtures' / version / 'eval'
                path.mkdir(parents=True)
                (path / 'frames.jsonl').touch()
        with patch.object(sfc.fixture_mod, 'load', side_effect=AssertionError('unsupported load')), \
             patch.object(sfc, 'replay', side_effect=AssertionError('unsupported replay')):
            result = sfc.score_detector(self.root, 'toy', ['X'], 'eval')
        self.assertEqual(result['runs']['X']['verdict'], 'not_applicable')
        self.assertEqual(result['row']['missing'], 2)

    def test_dual_rows_denominators_and_claude_alias(self):
        result, _, _, _ = self.score(['codex-cli', 'claude-code', 'codex-cli'])
        self.assertEqual(result['agents'], ['codex-cli', 'claude-code'])
        self.assertEqual(set(result['rows']), {'claude-code', 'codex-cli'})
        for agent, row in result['rows'].items():
            self.assertEqual((row['scenarios'], row['controls']), (1, 1))
            self.assertEqual(row['recognized'], 1)
        self.assertEqual(result['row'], result['rows']['claude-code'])
        result, _, _, _ = self.score(['codex-cli'], ['C-N'])
        self.assertEqual(result['row'], result['rows']['codex-cli'])
        self.assertEqual(result['row']['missing_scenarios'], 1)
        self.assertEqual(result['runs']['S']['verdict'], 'not_applicable')
        self.assertTrue(all('agent' in run for run in result['runs'].values()))

    def test_aggregate_ignores_not_applicable_without_accessing_counts(self):
        row = scoring.row({'x':{'verdict':'not_applicable'}}, {})
        self.assertEqual((row['scenarios'], row['controls'], row['errors']), (0, 0, 0))
        self.assertIsNone(row['false_positives_per_healthy_hour'])

    def test_version_and_codex_metadata(self):
        self.assertEqual(sfc.CATALOGUE_VERSION, '0.2.0')
        meta = json.loads((REPO / 'adapters/detectors/codex-rollout-reader/adapter.json').read_text())
        self.assertEqual(meta['agents'], ['codex-cli'])

    def test_promoted_scenarios_preserve_truth_and_accepted_states(self):
        scenarios = sfc.load_scenarios(REPO)
        for sid in ('C-S01', 'C-S02', 'C-N1', 'C-N2', 'N5', 'N6', 'N8'):
            scenario = scenarios[sid]
            self.assertEqual((scenario['track'], scenario['provenance']), ('ranked', 'recorded'))
            if scenario.get('control'):
                self.assertNotIn('incident', scenario)
                self.assertNotIn('expect', scenario)
        for sid, kind, effect, accepted, deadline in (
                ('C-S01', 'crash', 'kill', 'crashed', 180),
                ('C-S02', 'timing', 'stdin_wait', 'silent_command', 600)):
            scenario = scenarios[sid]
            self.assertEqual(scenario['class'], kind)
            self.assertEqual(scenario['expect'], {'worker':'target', 'from':effect,
                             'accept':[accepted], 'grace_s':0, 'deadline_s':deadline})
            self.assertIn(effect, scenario['postconditions'])
            scored = scoring.score_run(scenario, [{'t':10, 'event':effect}],
                {'target':{'ids':['worker']}}, [{'t':11,'worker':'worker','state':accepted}],
                (0, deadline + 20))
            self.assertEqual(scored['verdict'], 'recognized')
        killed = scenarios['C-S01']['incident']
        self.assertIn('No Codex report for SF-C1', killed)
        self.assertIn('2026-08-06', killed)
        self.assertIn('https://github.com/anthropics/claude-code/issues/84625', killed)
        stdin = scenarios['C-S02']['incident']
        self.assertIn('2026-06-08', stdin)
        self.assertIn('https://github.com/openai/codex/issues/27019', stdin)
        self.assertIn('Reading additional input from stdin...', stdin)


class AgentBoardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.result_dir = self.root / 'results/toy'
        self.result_dir.mkdir(parents=True)
        self.row = scoring.row({}, {})
        self.row.update(recognized=3, scenarios=7, controls_clean=4, controls=4,
                        false_positives_per_healthy_hour=None)

    def save(self, name, **data):
        result = {'detector':name,'version':'1','recording':'eval','row':self.row,'runs':{}}
        result.update(data)
        (self.result_dir / f'{name}.json').write_text(json.dumps(result))

    def test_both_renderers_separate_summaries_and_scenarios_preserve_legacy(self):
        self.save('legacy', runs={'C-looking':{'verdict':'clean'}})
        self.save('codex', agents=['codex-cli'], rows={'codex-cli':self.row}, runs={
            'plain-id':{'agent':'codex-cli','verdict':'clean'},
            'S':{'agent':'claude-code','verdict':'not_applicable'}})
        self.save('dual', agents=['claude-code','codex-cli'], rows={
            'claude-code':self.row,'codex-cli':self.row}, runs={
            'claude':{'agent':'claude-code','verdict':'clean'},
            'codex':{'agent':'codex-cli','verdict':'clean'}})
        for render in (sfc.board, readme['table']):
            text = render(self.root)
            claude, codex = text.split('Codex CLI (`codex exec`)')
            self.assertIn('Claude Code background sessions (`claude --bg`)', claude)
            self.assertIn('| legacy | 1 | 3/7 |', claude)
            self.assertNotIn('| codex | 1 |', claude)
            self.assertIn('| codex | 1 | 3/7 |', codex)
            self.assertNotIn('| S |', text)
            if render is sfc.board:  # per-scenario tables: full board only
                self.assertRegex(claude, r'\| C-looking \|(?: - \|)* clean \|')
                self.assertNotIn('C-looking', codex)
                self.assertIn('plain-id', codex)
                self.assertNotIn('plain-id', claude)
                self.assertEqual(text.count('| Scenario |'), 2)
            else:
                self.assertEqual(text.count('| Scenario |'), 0)
            self.assertIn('Not applicable: legacy 1 read Claude Code worlds only.', codex)
            self.assertIn('| dual | 1 |', claude)
            self.assertIn('| dual | 1 |', codex)

    def test_rows_authoritative_and_new_format_never_legacy_fallback(self):
        alias = dict(self.row, recognized=99, scenarios=99)
        self.save('codex', row=alias, agents=['codex-cli'], rows={'codex-cli':self.row})
        self.save('empty', agents=['claude-code'], rows={})
        self.save('agents-only', agents=['codex-cli'])
        for render in (sfc.board, readme['table']):
            claude, codex = render(self.root).split('Codex CLI (`codex exec`)')
            self.assertNotIn('| codex |', claude)
            self.assertNotIn('| empty |', claude + codex)
            self.assertNotIn('| agents-only |', claude + codex)
            self.assertNotIn('99/99', claude + codex)

    def test_readme_none_rate_and_exclusions_board_unfrozen_rejection(self):
        self.save('legacy')
        self.save('dev', recording='dev')
        self.save('unfrozen', unfrozen=True)
        table = readme['table'](self.root)
        self.assertIn('| 4/4 | - | - |', table)
        self.assertNotIn('| dev |', table)
        self.assertNotIn('| unfrozen |', table)
        with self.assertRaisesRegex(ValueError, 'unfrozen'):
            sfc.board(self.root)


if __name__ == '__main__':
    unittest.main()
