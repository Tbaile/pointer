import json
from pathlib import Path
import unittest
from unittest.mock import patch


DIR = Path(__file__).resolve().parents[2] / 'resources/diagnostics'


def collector(name):
    ns = {}
    for file in ('common', name):
        exec(compile((DIR / (file + '.py')).read_text(), file, 'exec'), ns)
    return ns


class DialplanTests(unittest.TestCase):
    def setUp(self):
        self.ns = collector('dialplan')
        self.parse = self.ns['project_dialplan']

    def test_inherited_extension(self):
        text = """[ Included context 'ext-local' created by 'pbx_config' ]
  '229' =>           1. Dial(PJSIP/secret-user)       [extensions.conf:23]
    [next]           2. Goto(from-internal,s,1)       [extensions.conf:24]
-= 1 extension (2 priorities) in 1 context. =-
"""
        result = self.parse(text, True)
        self.assertEqual([x['application'] for x in result['steps']], ['Dial', 'Goto'])
        self.assertEqual(result['steps'][1]['target']['priority'], 1)
        self.assertEqual(result['steps'][0]['context'], 'ext-local')
        self.assertNotIn('secret-user', str(result))
        self.assertNotIn('229', str(result))

    def test_matching_definitions_are_separate(self):
        text = """[ Context 'from-internal' created by 'pbx_config' ]
  '229' =>           1. Dial(PJSIP/private)       [pbx_config]
  '_2XX' =>          1. Hangup()                  [pbx_config]
-= 2 extensions (2 priorities) in 1 context. =-
"""
        result = self.parse(text, True)
        self.assertEqual(result['matching_definitions'], 2)
        self.assertEqual([x['definition'] for x in result['steps']], [1, 2])

    def test_absence_parser_and_counts(self):
        self.assertEqual(self.parse("There is no existence of 'a' context", False)['status'], 'context_absent')
        self.assertEqual(self.parse("There is no existence of 2@a extension", True)['status'], 'extension_unmatched')
        with self.assertRaises(self.ns['ReadError']):
            self.parse('No such command', False)
        text = "[ Context 'from-internal' created by 'pbx_config' ]\n  Include =>  'secret-client' [pbx_config]\n-= 0 extensions (0 priorities) in 1 context. =-"
        self.assertEqual(self.parse(text, False)['includes'], ['context-1'])

    def test_partial_steps_cannot_be_reported_as_complete(self):
        with self.assertRaises(self.ns['ReadError']):
            self.parse("[ Context 'abc' created by 'pbx' ]\nnot a supported step\n-= 1 extension (1 priority) in 1 context. =-", True)


class CallTests(unittest.TestCase):
    def setUp(self):
        self.ns = collector('call_attempt')
        self.project = self.ns['project_call']
        self.row = dict(uniqueid='secret-id', calldate='2026-03-04 10:10:10',
                        disposition='ANSWERED', billsec=2, duration=5)
        self.event = dict(uniqueid='secret-id', eventtime='2026-03-04 10:10:15', eventtype='HANGUP')

    def test_multiple_legs_and_correlated_events(self):
        data = self.project(dict(cdr=[dict(self.row, uniqueid='other', disposition='BUSY'), self.row],
                                 cel=[self.event, dict(self.event, uniqueid='unknown')]))
        self.assertEqual([x['disposition'] for x in data['cdr']['entries']], ['BUSY', 'ANSWERED'])
        self.assertEqual([x['leg'] for x in data['cel']['entries']], ['leg-2', None])
        self.assertNotIn('secret-id', str(data))

    def test_independent_caps_absence_and_failed_reads(self):
        for cdr, cel, cdr_status, cel_status in [(None, [], 'unavailable', 'empty'),
                ([self.row] * 33, [self.event] * 129, 'capped', 'capped'), ([], None, 'empty', 'unavailable')]:
            data = self.project(dict(cdr=cdr, cel=cel))
            self.assertEqual((data['cdr']['status'], data['cel']['status']), (cdr_status, cel_status))
        with self.assertRaises(self.ns['ReadError']):
            self.project(dict(cdr=None, cel=None))
        self.assertEqual(self.project({'status': 'ambiguous'})['status'], 'ambiguous')

    def test_limited_discovery_remains_visible_with_or_without_a_match(self):
        coverage = {'cdr': 'read', 'cel': 'limited'}
        match = self.project(dict(discovery=coverage, status='partial_match', cdr=[self.row], cel=[]))
        self.assertEqual(match['discovery'], coverage)
        self.assertEqual(match['status'], 'partial_match')
        absent = self.project(dict(discovery=coverage, status='partial_no_match'))
        self.assertEqual(absent, dict(source='cdr_cel', discovery=coverage, status='partial_no_match'))

    def test_time_window_conversion_and_scope(self):
        seen = []
        def read(argv, **kwargs):
            if 'printenv' in argv:
                return 'Europe/Rome'
            import base64
            import re
            params = json.loads(base64.b64decode(re.search("base64_decode\\('([^']+)'", kwargs['stdin'])[1]))
            seen.append(params)
            self.assertNotIn('12345', ' '.join(argv))
            return '{"status":"no_match"}'
        params = dict(module='nethvoice1', caller='12345', callee='55555',
                      **{'from': '2026-03-01T10:00:00Z', 'to': '2026-03-01T10:10:00Z'})
        with patch.dict(self.ns, read=read):
            self.ns['collect'](params, {'prefix': []})
            self.assertEqual(seen[0]['from'], '2026-03-01 11:00:00')
            with self.assertRaises(self.ns['ReadError']):
                self.ns['collect'](dict(params, to='2026-03-01T11:00:00Z'), {'prefix': []})


class BudgetTests(unittest.TestCase):
    def test_deadline_preserves_other_layers(self):
        import sys
        import time
        ns = collector('runtime')
        def available(ctx):
            return {'units': []}
        def slow(ctx):
            ns['read']([sys.executable, '-c', 'import time; time.sleep(3)'])
            self.fail('expected a timeout')
        def after_budget(ctx):
            with patch('subprocess.Popen', side_effect=AssertionError('budget exhausted')):
                ns['read'](['podman', 'info'])
        with patch.dict(ns, READ_DEADLINE=time.monotonic() + 0.1, unit_evidence=available,
                        container_evidence=slow, storage_evidence=after_budget):
            result = ns['collect']({}, {'rootless': True})
        self.assertEqual('read', result['systemd']['status'])
        self.assertEqual('timeout', result['podman']['reason'])
        self.assertEqual('timeout', result['filesystem']['reason'])
