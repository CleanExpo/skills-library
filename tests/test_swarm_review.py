"""RA-7315 inert contract tests; no model requests or production state."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'skills/pr-release-gate/scripts/swarm_review.py'
SPEC = importlib.util.spec_from_file_location('swarm_review', SCRIPT)
subject = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(subject)
BASE, HEAD = '1' * 40, '2' * 40


def finding(severity):
    return {'severity': severity, 'title': 'INERT ' + severity, 'file': 'sample.py',
            'line': 1, 'quoted_line': 'dangerous_call()',
            'reproduction': 'INERT', 'suggested_fix': 'INERT'}


def report(severities=(), verdict='FAIL'):
    return {'schema': 2, 'reviewer_agent': 'inert/reviewer', 'base_sha': BASE,
            'head_sha': HEAD, 'verdict': verdict,
            'blocking_findings': [finding(s) for s in severities], 'checklist': [],
            'coverage': {'reviewed': ['sample.py'], 'not_reviewed': []}}


class ParserContract(unittest.TestCase):
    def test_mixed_severities_preserve_author_verdict_and_dictionaries(self):
        value = report(['P0', 'P1', 'P2', 'P3'])
        parsed = subject.extract_json(json.dumps(value))
        self.assertIsNotNone(parsed, 'P2 must not discard the P0/P1 report')
        self.assertEqual(parsed['verdict'], 'FAIL')
        self.assertEqual(parsed['blocking_findings'], value['blocking_findings'][:2])
        self.assertEqual(parsed['demoted_findings'], value['blocking_findings'][2:])


    def test_invalid_shapes_are_rejected_without_exceptions(self):
        for key, values in {
            'schema': [None, True, '2', 1],
            'verdict': [None, 'PASS|FAIL', 'pass'],
            'blocking_findings': [None, {}, 'P2', [None], ['P2'], [finding('P9')]],
            'demoted_findings': [None, {}, 'P2', [None], [finding('P0')], [finding('P9')]],
            'checklist': [None, {}, 'item', [None], [{'id': []}]],
            'coverage': [None, [], {'reviewed': [None]}, {'reviewed': {}, 'not_reviewed': []}],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    obj = report(verdict='PASS')
                    obj[key] = value
                    self.assertIsNone(subject.extract_json(json.dumps(obj)))
        for value in ({}, {'verdict': 'PASS'}, {'verdict': 'PASS', 'schema': 2}):
            self.assertIsNone(subject.extract_json(json.dumps(value)))

    def test_selection_rejects_ambiguous_or_damaged_reports(self):
        clean, fail = report(verdict='PASS'), report(['P0'])
        malformed = {**fail, 'blocking_findings': [finding('P9')]}
        for text in (json.dumps(clean) + json.dumps(fail),
                     json.dumps(malformed) + json.dumps(clean),
                     json.dumps(fail)[:-1] + ' ' + json.dumps(clean)):
            with self.subTest(text=text):
                self.assertIsNone(subject.extract_json(text))
        quoted = report(['P0'])
        quoted['blocking_findings'][0]['title'] = 'braces { and escaped "quotes" }'
        for text in (json.dumps(quoted), 'prose ```json\n' + json.dumps(quoted) + '\n```',
                     '{"verdict":"PASS"} ' + json.dumps(quoted),
                     '{"verdict":"PASS|FAIL","schema":2} ' + json.dumps(quoted)):
            self.assertEqual(subject.extract_json(text), quoted)
        self.assertEqual(subject.extract_json(json.dumps(clean) * 2), clean)

    def test_duplicate_keys_do_not_hide_blockers(self):
        text = json.dumps(report(['P0']))
        text = text[:-1] + ', "blocking_findings": []}'
        self.assertIsNone(subject.extract_json(text))

    def test_supplied_observations_preserved_before_moved_findings(self):
        value = report(['P0', 'P2'])
        value['demoted_findings'] = [finding('P3')]
        result = subject.extract_json(json.dumps(value))
        self.assertEqual(result['demoted_findings'], [finding('P3'), finding('P2')])
        self.assertEqual(result['blocking_findings'], [finding('P0')])


DIFF = ('diff --git a/sample.py b/sample.py\n--- a/sample.py\n+++ b/sample.py\n'
        '@@ -0,0 +1 @@\n+dangerous_call()\n')


class PanelContract(unittest.TestCase):
    def pipeline(self, payload, status='ok', controls=True, stale=False, key=True):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            diff = root / 'diff.txt'
            diff.write_text(DIFF)
            out = root / 'out'
            out.mkdir()
            dest = out / 'reviewer-report.json'
            if stale:
                dest.write_text(json.dumps({'verdict': 'PASS', 'head_sha': 'stale'}))

            def fake_model(model, *args):
                value = payload if model == 'inert/a' else report(verdict='PASS')
                return {'model': model, 'status': status if model == 'inert/a' else 'ok',
                        'text': value if isinstance(value, str) else json.dumps(value),
                        'prompt_tokens': 0, 'elapsed_s': 0}

            argv = ['swarm', '--diff', str(diff), '--base', BASE, '--head', HEAD,
                    '--out', str(out), '--models', 'inert/a,inert/b' if controls else 'inert/a']
            env = {'OPENROUTER_API_KEY': 'INERT-NOT-A-CREDENTIAL'} if key else {}
            with patch.dict(os.environ, env, clear=True), patch.object(sys, 'argv', argv), \
                 patch.object(subject, 'call_model', fake_model), \
                 patch('urllib.request.urlopen', side_effect=AssertionError('network forbidden')), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = subject.main()
            return (rc, json.loads(dest.read_text()) if dest.exists() else None,
                    json.loads((out / 'panel-diagnostic.json').read_text())
                    if (out / 'panel-diagnostic.json').exists() else None)

    def test_mixed_blockers_and_observations_reach_consensus(self):
        rc, result, diagnostic = self.pipeline(report(['P0', 'P2', 'P3']))
        self.assertEqual(rc, 1)
        self.assertEqual(result['verdict'], 'FAIL')
        self.assertEqual(result['blocking_findings'][0]['severity'], 'P0')
        self.assertEqual([f['severity'] for f in result['demoted_findings']], ['P2', 'P3'])
        self.assertTrue(all(f['reviewer_agent'] == 'inert/a' for f in result['demoted_findings']))
        member = next(p for p in result['panel'] if p['model'] == 'inert/a')
        self.assertEqual(member['findings_demoted'], 2)

    def test_incomplete_panel_never_publishes_pass_and_replaces_stale_report(self):
        values = ['{broken', report(['P9']), report(['P2']), report(),
                  {**report(verdict='PASS'), 'head_sha': 'wrong'},
                  {**report(verdict='PASS'), 'base_sha': 'wrong'}]
        for value in values:
            for controls in (True, False):
                with self.subTest(value=value, controls=controls):
                    rc, result, diagnostic = self.pipeline(value, controls=controls, stale=True)
                    self.assertEqual(rc, 2)
                    self.assertFalse(result and result['verdict'] == 'PASS')
                    self.assertIsNotNone(diagnostic)
                    self.assertFalse(diagnostic['integrity_complete'])

    def test_transport_errors_and_missing_key_fail_closed(self):
        for status in ('http_error', 'transport_error', 'api_error'):
            with self.subTest(status=status):
                rc, result, diagnostic = self.pipeline(report(verdict='PASS'), status=status, stale=True)
                self.assertEqual(rc, 2)
                self.assertFalse(result and result['verdict'] == 'PASS')
                self.assertIsNotNone(diagnostic)
        rc, result, diagnostic = self.pipeline(report(verdict='PASS'), key=False, stale=True)
        self.assertEqual(rc, 2)
        self.assertFalse(result and result['verdict'] == 'PASS')
        self.assertIsNotNone(diagnostic)

    def test_clean_complete_pass_including_nonblocking_observations(self):
        for value in (report(verdict='PASS'), report(['P2', 'P3'], verdict='PASS')):
            rc, result, diagnostic = self.pipeline(value)
            self.assertEqual(rc, 0)
            self.assertEqual(result['verdict'], 'PASS')
            self.assertEqual(result['blocking_findings'], [])

    def test_real_verifier_retains_p1_and_rejects_bad_citations_without_pass(self):
        rc, result, _ = self.pipeline(report(['P1']))
        self.assertEqual(rc, 1)
        for key, value in (('file', 'wrong.py'), ('quoted_line', 'removed_call()')):
            obj = report(['P0'])
            obj['blocking_findings'][0][key] = value
            rc, result, diagnostic = self.pipeline(obj)
            self.assertEqual(rc, 2)
            self.assertFalse(result and result['verdict'] == 'PASS')


if __name__ == '__main__':
    unittest.main()
