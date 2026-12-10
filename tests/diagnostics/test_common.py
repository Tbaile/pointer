"""Local module identity remains available without the cluster API."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, mock_open, patch


COLLECTOR = Path(__file__).resolve().parents[2] / 'resources' / 'diagnostics' / 'common.py'
collector = {}
exec(compile(COLLECTOR.read_text(), str(COLLECTOR), 'exec'), collector)


class LocalModuleTests(unittest.TestCase):
    def setUp(self):
        self.node = '2'
        self.flags = ['rootless']
        self.image = 'ghcr.io/nethvoice/nethvoice:1.7.7'
        self.commands = []

    def read(self, args, **kwargs):
        prefix = ['/usr/local/agent/pyenv/bin/python3', '-I', '-c', collector['REPLICA_READ']]
        self.assertEqual(prefix, args[:len(prefix)])
        query = tuple(args[len(prefix):])
        self.commands.append(query)
        return json.dumps({('HGET', 'cluster/module_node', 'nethvoice1'): self.node,
                           ('SMEMBERS', 'module/nethvoice1/flags'): self.flags,
                           ('HGET', 'module/nethvoice1/environment', 'IMAGE_URL'): self.image}[query])

    def context(self):
        with patch.dict(collector, read=self.read), patch('builtins.open', mock_open(read_data='AGENT_ID=node/2\n')):
            return collector['module_context']('nethvoice1')

    def test_worker_local_module_without_cluster_credentials(self):
        ctx = self.context()
        self.assertEqual(('2', 'nethvoice', '1.7.7'), (ctx['node'], ctx['product'], ctx['version']))
        self.assertEqual(['runagent', '-m', 'nethvoice1'], ctx['prefix'])
        self.flags = ['rootfull', 'core_module']
        self.assertEqual([], self.context()['prefix'])

    def test_unknown_or_remote_module_stops_before_reading_its_attributes(self):
        for value, error in ((None, 'unknown_module'), ('3', 'module_not_local')):
            self.node = value
            self.commands.clear()
            with self.assertRaisesRegex(collector['ReadError'], error):
                self.context()
            self.assertEqual(1, len(self.commands))

    def test_incomplete_or_contradictory_permissions_never_assume_rootful(self):
        for self.flags in ([], ['rootfull', 'rootless'], ['core_module']):
            with self.assertRaisesRegex(collector['ReadError'], 'unknown_context'):
                self.context()

    def test_replica_reader_uses_default_read_only_replica_and_serializes_redis_sets(self):
        agent = Mock()
        agent.redis_connect.return_value.smembers.return_value = {'rootless', 'core_module'}
        args = ['-c', 'SMEMBERS', 'module/nethvoice1/flags']
        with patch.dict(sys.modules, agent=agent), patch.object(sys, 'argv', args), redirect_stdout(StringIO()) as out:
            exec(collector['REPLICA_READ'], {})
        agent.redis_connect.assert_called_once_with(use_replica=True)
        agent.redis_connect.return_value.smembers.assert_called_once_with('module/nethvoice1/flags')
        self.assertEqual(['core_module', 'rootless'], json.loads(out.getvalue()))
