"""Synthetic NS8 command results exercised through the collector entry point."""
import json
from pathlib import Path
import unittest
from unittest.mock import mock_open, patch


DIR = Path(__file__).resolve().parents[2] / 'resources' / 'diagnostics'
collector = {}
for name in ('common', 'signaling'):
    exec(compile((DIR / (name + '.py')).read_text(), name, 'exec'), collector)


class SignalingTests(unittest.TestCase):
    def setUp(self):
        self.module = 'nethvoice1'
        self.proxy = 'nethvoice-proxy1'
        self.ctx = {'module': self.module, 'prefix': ['runagent', '-m', self.module], 'rootless': True,
                    'node': '1', 'version': '2.0.0'}
        self.placements = {self.module: '1', self.proxy: '1'}
        self.api_available = True
        self.udp_bind = '0.0.0.0'
        self.ss_extra = ''
        self.env = {'ASTERISK_SIP_PORT': '20133', 'ASTERISK_SIP_UDP_PORT': '21999', 'ASTERISK_SIPS_PORT': '20134',
                    'ASTERISK_WSS_PORT': '20135', 'NETHVOICE_HOST': 'pbx.example.test', 'PROXY_IP': '192.0.2.1'}
        self.ports = [{'name': name, 'port': self.env[key], 'protocol': proto}
                      for name, proto, key in collector['PORTS'].values() if key != 'ASTERISK_WSS_PORT']
        self.uri = 'sip:192.0.2.1:21999'
        self.rows = [[23, self.uri]]
        self.sip_port = 21999
        self.set_id = 23
        self.flags = 'AP'
        self.owner = '("asterisk",pid=123,fd=5)'

    def read(self, argv, **kwargs):
        if collector['REPLICA_READ'] in argv:
            data = {('HGETALL', 'cluster/module_node'): self.placements,
                    ('HGET', 'cluster/module_node', self.proxy): self.placements.get(self.proxy),
                    ('SMEMBERS', 'module/' + self.proxy + '/flags'): ['rootless'],
                    ('HGET', 'module/' + self.proxy + '/srv/tcp/sip', 'host'): self.env['PROXY_IP'],
                    ('HGET', 'module/' + self.proxy + '/environment', 'IMAGE_URL'): 'ghcr.io/nethvoice/nethvoice-proxy:1.0.0'}
            return json.dumps(data[tuple(argv[argv.index(collector['REPLICA_READ']) + 1:])])
        if 'api-cli' in argv:
            if not self.api_available:
                raise collector['ReadError']('denied')
            op = argv[2].split('/')[-1]
            return json.dumps({'list-actions': ['get-ports-list', 'list-service-providers'],
                               'get-ports-list': self.ports, 'list-service-providers': [{'module_id': self.proxy, 'host': self.env['PROXY_IP']}]}[op])
        if 'python3' in argv:
            return json.dumps(self.env)
        if 'top' in argv:
            return 'HPID COMMAND\n123 asterisk\n'
        if 'ss' in argv:
            return '\n'.join(f'{proto} {state} 0 0 {host}:{port} *:* users:({self.owner}) {self.ss_extra}'
                             for proto, state, host, port in [('tcp', 'LISTEN', '*', 20133),
                             ('udp', 'UNCONN', self.udp_bind, self.sip_port), ('tcp', 'LISTEN', '*', 20134),
                             ('tcp', 'LISTEN', '127.0.0.1', 20135)])
        if 'postgres' in argv:
            self.assertIn(":'domain'", kwargs['stdin'])
            self.assertNotIn(self.env['NETHVOICE_HOST'], kwargs['stdin'])
            return '\n'.join(json.dumps(r) for r in self.rows)
        if 'kamcmd' in argv:
            return f'NRSETS: 1\nSET: {{\n ID: {self.set_id}\n TARGETS: {{\n DEST: {{\n URI: {self.uri}\n FLAGS: {self.flags}\n }}\n }}\n }}\n'
        self.fail(f'unexpected read {argv!r}')

    def collect(self):
        with patch.dict(collector, read=self.read), patch('builtins.open', mock_open(read_data='AGENT_ID=node/1\n')):
            return collector['collect']({'module': self.module}, self.ctx)

    def test_split_ports(self):
        result = self.collect()
        self.assertEqual('consistent', result['status'])
        self.assertEqual([21999], result['persisted_route']['ports'])
        self.assertEqual('owned', result['listeners']['ports']['wss']['status'])

    def test_shared_contract(self):
        del self.env['ASTERISK_SIP_UDP_PORT']
        self.ports = [{'name': 'Asterisk SIP', 'port': '20133', 'protocol': 'udp/tcp'}]
        self.uri = 'sip:192.0.2.1:20133'
        self.rows = [[23, self.uri]]
        self.sip_port = 20133
        self.assertEqual('consistent', self.collect()['status'])

    def test_bad_udp_never_falls_back_to_shared(self):
        self.ports = [{'name': 'Asterisk SIP', 'port': '20133', 'protocol': 'udp/tcp'}]
        for value in ('0', '65536', '', '21999x'):
            self.env['ASTERISK_SIP_UDP_PORT'] = value
            result = self.collect()
            self.assertEqual('invalid', result['allocations']['udp']['status'])
            self.assertEqual('unavailable', result['persisted_route']['status'])
            self.assertEqual('consistent', result['dispatcher']['status'])

    def test_duplicate_persisted_route(self):
        self.rows.append([23, self.uri])
        self.assertEqual('mismatched', self.collect()['persisted_route']['status'])

    def test_active_uri_in_other_set(self):
        self.set_id = 24
        self.assertEqual('missing', self.collect()['dispatcher']['status'])

    def test_missing_and_inactive_destinations(self):
        self.flags = 'IX'
        self.assertEqual('mismatched', self.collect()['dispatcher']['status'])
        self.rows = []
        self.assertEqual('missing', self.collect()['persisted_route']['status'])

    def test_dispatcher_empty_fault_differs_from_read_failure(self):
        real_read = collector['read']
        fixture_read = self.read
        commands = (
            ('missing', "printf 'error: 500 - No Destination Sets\\n'; exit 1"),
            ('unavailable', "printf 'Permission denied\\n' >&2; exit 1"),
            ('unavailable', "printf 'Connection refused\\n' >&2; exit 1"),
        )
        for expected, command in commands:
            with self.subTest(expected=expected, command=command):
                def read(argv, **kwargs):
                    if 'kamcmd' in argv:
                        return real_read(['sh', '-c', command], **kwargs)
                    return fixture_read(argv, **kwargs)
                self.read = read
                out = self.collect()
                self.assertEqual('consistent', out['persisted_route']['status'])
                self.assertEqual(expected, out['dispatcher']['status'])
                self.assertEqual('inconsistent' if expected == 'missing' else 'unknown', out['status'])

    def test_owner_visibility_and_foreign_process(self):
        self.owner = ''
        self.assertEqual('unknown', self.collect()['status'])
        self.owner = '("asterisk",pid=456,fd=5)'
        self.assertEqual('mismatched', self.collect()['listeners']['ports']['udp']['status'])

    def test_invalid_dispatcher_and_permissions(self):
        self.flags = '??'
        self.assertEqual('unavailable', self.collect()['dispatcher']['status'])
        real = self.read
        def denied(args, **kwargs):
            if 'postgres' in args:
                raise collector['ReadError']('denied')
            return real(args, **kwargs)
        self.read = denied
        result = self.collect()
        self.assertEqual('unavailable', result['persisted_route']['status'])
        self.assertEqual('owned', result['listeners']['ports']['udp']['status'])

    def test_other_node_never_read(self):
        self.placements[self.proxy] = '2'
        result = self.collect()
        self.assertIsNone(result['proxy']['module'])
        self.assertEqual('unavailable', result['persisted_route']['status'])

    def test_worker_without_api_credentials_uses_replica_and_local_allocations(self):
        self.api_available = False
        result = self.collect()
        self.assertEqual('consistent', result['status'])
        self.assertIn('redis/srv/tcp/sip', result['proxy']['source'])
        self.assertEqual(['ASTERISK_SIP_UDP_PORT'], result['allocations']['udp']['source'])

    def test_explicit_udp_transport_equivalent_in_both_layers(self):
        self.rows = [[23, self.uri + ';transport=UDP']]
        result = self.collect()
        self.assertEqual('consistent', result['status'])
        self.assertEqual([21999], result['persisted_route']['ports'])
        self.rows = [[23, self.uri + ';transport=tcp']]
        result = self.collect()
        self.assertEqual('mismatched', result['persisted_route']['status'])
        self.assertEqual('mismatched', result['dispatcher']['status'])

    def test_ipv6_normalization_and_default_udp_port(self):
        self.env.update(PROXY_IP='2001:db8::1', ASTERISK_SIP_UDP_PORT='5060')
        self.ports[1]['port'] = self.sip_port = 5060
        self.uri = 'sip:[2001:db8::1]'
        self.rows = [[23, 'sip:[2001:0db8:0:0:0:0:0:1]:5060;transport=udp']]
        self.udp_bind = '[::]'
        self.assertEqual('consistent', self.collect()['status'])
        self.udp_bind = '0.0.0.0'
        self.assertEqual('mismatched', self.collect()['listeners']['ports']['udp']['status'])

    def test_ipv4_destination_requires_evidence_of_dual_stack_for_v6_wildcard(self):
        for bind in ('[::]', '*'):
            self.udp_bind = bind
            for marker, expected in (('', 'unavailable'), ('v6only:1', 'mismatched'), ('v6only:0', 'owned')):
                self.ss_extra = marker
                self.assertEqual(expected, self.collect()['listeners']['ports']['udp']['status'])

    def test_api_unavailable_shared_contract_is_version_specific(self):
        self.api_available = False
        self.ctx['version'] = '1.7.7'
        self.sip_port = 20133
        self.uri = 'sip:192.0.2.1:20133'
        self.rows = [[23, self.uri]]
        del self.env['ASTERISK_SIP_UDP_PORT']
        self.assertEqual('consistent', self.collect()['status'])
        self.env['ASTERISK_SIP_UDP_PORT'] = ''
        self.assertEqual('invalid', self.collect()['status'])
        del self.env['ASTERISK_SIP_UDP_PORT']
        self.ctx['version'] = 'unverified'
        self.assertEqual('unavailable', self.collect()['allocations']['udp']['status'])
