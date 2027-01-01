import base64
from contextlib import ExitStack
from datetime import datetime, timedelta
import http.client
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from controller import Controller, Problem, ThreadingHTTPServer, WebHandler, open_web

MAC = '02:00:00:00:00:01'


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self.tmp.name)
        self.app = Controller(self.directory)

    def tearDown(self):
        self.app.db.close()
        self.tmp.cleanup()

    def test_legacy_migration_and_names(self):
        self.app.db.close()
        (self.directory / 'devices.db').unlink()
        with sqlite3.connect(self.directory / 'devices.db') as db:
            db.execute('CREATE TABLE devices(mac TEXT PRIMARY KEY, name TEXT NOT NULL)')
            db.execute('INSERT INTO devices VALUES(?,?)', (MAC, '原设备'))
        self.app = Controller(self.directory)
        self.assertEqual(self.app.snapshot()['devices'][0]['outlets'], ['', '', ''])
        self.app.change('/api/device', dict(mac=MAC, name='鱼缸', outlets=['灯', '过滤', '加热']))
        self.app.change('/api/device', dict(mac=MAC, name='改名'))
        self.assertEqual(self.app.snapshot()['devices'][0]['outlets'], ['灯', '过滤', '加热'])
        with self.assertRaises(Problem):
            self.app.change('/api/device', dict(mac=MAC, name='x', outlets=['incomplete']))
        self.assertEqual(self.app.snapshot()['devices'][0]['name'], '改名')

    def test_individual_outlet_rename(self):
        self.app.change('/api/device', dict(mac=MAC, name='strip', outlets=['A', 'B', 'C']))
        self.app.change('/api/outlet', dict(mac=MAC, channel=2, name='New name'))
        device = self.app.snapshot()['devices'][0]
        self.assertEqual(device['outlets'], ['A', 'New name', 'C'])
        self.assertEqual(self.app.snapshot()['version'], __import__('controller').VERSION)
        self.app.change('/api/outlet', dict(mac=MAC, channel=2, name=''))
        self.assertEqual(self.app.snapshot()['devices'][0]['outlets'], ['A', '', 'C'])
        for channel in (0, 4, True):
            with self.assertRaises(Problem):
                self.app.change('/api/outlet', dict(mac=MAC, channel=channel, name='invalid'))

    def test_logs_and_retention(self):
        self.app.change('/api/device', dict(mac=MAC, name='鱼缸', outlets=['灯', '', '']))
        with self.assertRaises(Problem):
            self.app.switch(MAC, 1, True, source='schedule')
        entry = self.app.logs()[0]
        self.assertEqual((entry['outlet'], entry['source'], entry['outcome']), ('灯', 'schedule', '插排离线'))
        old = datetime.now() - timedelta(days=8)
        path = self.directory / ('operations-' + old.date().isoformat() + '.jsonl')
        path.write_text('{}\n')
        self.app.configure(dict(retention_days=7, password_required=True, password='new-secret'))
        self.assertFalse(path.exists())
        all_logs = ''.join(p.read_text() for p in self.directory.glob('operations-*'))
        self.assertNotIn('new-secret', all_logs)
        self.assertEqual(self.app.settings()['retention_days'], 7)
        with self.assertRaises(Problem):
            self.app.configure(dict(retention_days=0, password_required=True))
        self.assertEqual(self.app.settings()['retention_days'], 7)

    def test_auth_change_no_restart_and_http(self):
        with ExitStack() as stack:
            with patch.object(ThreadingHTTPServer, 'server_bind'), patch.object(ThreadingHTTPServer, 'server_activate'):
                server = open_web(stack, '127.0.0.1', 0, self.app,
                                  b'Basic ' + base64.b64encode(b'dc1:initial-test'),
                                  Path(__file__).with_name('index.html').read_bytes())
            def call(path, payload=None, password=None, csrf=True):
                client, peer = socket.socketpair()
                def serve():
                    with peer:
                        WebHandler(peer, ('127.0.0.1', 1), server)
                thread = threading.Thread(target=serve)
                thread.start()
                with client:
                    conn = http.client.HTTPConnection('localhost')
                    conn.sock = client
                    headers = {'Content-Type': 'application/json'}
                    if password:
                        headers['Authorization'] = 'Basic ' + base64.b64encode(('dc1:' + password).encode()).decode()
                    if csrf:
                        headers['X-DC1'] = '1'
                    conn.request('POST' if payload is not None else 'GET', path,
                                 json.dumps(payload) if payload is not None else None, headers)
                    response = conn.getresponse()
                    result = response.status, response.read()
                    thread.join()
                    return result
            self.assertEqual(call('/api/state')[0], 401)
            self.assertEqual(call('/api/settings', dict(retention_days=14, password_required=True, password='changed-pass'), 'initial-test')[0], 200)
            self.assertEqual(call('/api/state', password='initial-test')[0], 401)
            self.assertEqual(call('/api/state', password='changed-pass')[0], 200)
            self.assertEqual(call('/api/settings', dict(retention_days=14, password_required=False), 'changed-pass')[0], 200)
            self.assertEqual(call('/api/state')[0], 200)
            self.assertEqual(call('/api/logs')[0], 200)
            self.assertEqual(call('/api/settings', dict(retention_days=14, password_required=True), csrf=False)[0], 403)
            self.assertEqual(call('/api/settings', dict(retention_days=14, password_required=True))[0], 200)
            self.assertEqual(call('/api/state')[0], 401)
            self.assertEqual(call('/api/state', password='changed-pass')[0], 200)


if __name__ == '__main__':
    unittest.main()
