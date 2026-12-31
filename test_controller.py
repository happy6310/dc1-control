import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import http.client
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

from controller import Controller, DeviceHandler, DeviceServer, WebHandler

A = '00:01:02:03:04:05'
B = '00:01:02:03:04:06'


class FakeStrip:
    def __init__(self, port, mac, mask):
        self.mac, self.mask = mac, mask
        self.ignore = False
        self.writes = []
        self.sock = socket.create_connection(('127.0.0.1', port))
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        try:
            activate = json.dumps({'action': 'activate=', 'params': {'mac': self.mac}}).encode()
            self.sock.sendall(activate[:7])
            self.sock.sendall(activate[7:])  # No newline on this firmware example.
            with self.sock.makefile('rb') as inbound:
                for line in inbound:
                    packet = json.loads(line)
                    if packet['uuid'] != self.mac:
                        return
                    if packet['action'] == 'datapoint=':
                        self.writes.append(packet['params']['status'])
                        if not self.ignore:
                            self.mask = int(str(packet['params']['status']), 2)
                    else:
                        ack = {'msg': 'get datapoint success', 'uuid': self.mac,
                               'result': {'status': format(self.mask, '04b')}}
                        self.sock.sendall(b'{}' + json.dumps(ack).encode() + b'\n')
        except OSError:
            pass

    def close(self):
        self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()
        self.thread.join(1)


class Integration(unittest.TestCase):
    def test_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.exercise(Path(tmp))

    def exercise(self, directory):
        app = Controller(directory)
        with DeviceServer(('127.0.0.1', 0), DeviceHandler) as devices, ThreadingHTTPServer(('127.0.0.1', 0), WebHandler) as web:
            devices.app = web.app = app
            web.page = Path(__file__).with_name('index.html').read_bytes()
            web.auth = b'Basic ' + base64.b64encode(b'dc1:test-only')
            for server in (devices, web):
                threading.Thread(target=server.serve_forever, daemon=True).start()

            def call(path, data=None, auth=True, csrf=True):
                con = http.client.HTTPConnection(*web.server_address, timeout=10)
                headers = {'Content-Type': 'application/json'}
                if auth:
                    headers['Authorization'] = web.auth.decode()
                if csrf:
                    headers['X-DC1'] = '1'
                try:
                    con.request('GET' if data is None else 'POST', path,
                                None if data is None else json.dumps(data), headers)
                    response = con.getresponse()
                    body = response.read()
                    return response.status, body if path == '/' else json.loads(body)
                finally:
                    con.close()

            def wait_for(check):
                deadline = time.monotonic() + 7
                while not check():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.05)

            self.assertEqual(call('/api/state', auth=False)[0], 401)
            self.assertIn('添加设备'.encode(), call('/')[1])
            self.assertEqual(call('/api/device', {'mac': A, 'name': 'test'}, csrf=False)[0], 403)
            a = FakeStrip(devices.server_address[1], A, 1)
            b = FakeStrip(devices.server_address[1], B, 5)
            try:
                wait_for(lambda: len(call('/api/state')[1]['nearby']) == 2)
                for mac in (A, B):
                    self.assertEqual(call('/api/device', {'mac': mac, 'name': '设备' + mac[-1]})[0], 200)
                def toggle(channel):
                    return call('/api/switch', dict(mac=A, channel=channel, on=True))[0]
                with ThreadPoolExecutor(max_workers=2) as pool:
                    self.assertEqual(list(pool.map(toggle, (1, 3))), [200, 200])
                self.assertEqual((a.mask, b.mask), (11, 5))
                self.assertFalse(b.writes)
                a.mask = 1  # Physical button changed the switches.
                wait_for(lambda: call('/api/state')[1]['devices'][0]['mask'] == 1)
                a.ignore = True
                self.assertEqual(toggle(1), 409)
                a.ignore = False
                now = datetime(2026, 12, 28, 8, 30)  # Monday
                rule = dict(mac=B, channel=2, on=False, clock='08:30', days=1)
                self.assertEqual(call('/api/rule', rule)[0], 200)
                self.assertEqual(call('/api/rule', rule)[0], 409)
                self.assertFalse(app.due(datetime(2026, 12, 29, 8, 30))[0])
                rows, stamp = app.due(now)
                self.assertEqual(len(rows), 1)
                app.run_rule(rows[0], stamp)
                self.assertEqual(b.mask, 1)
                self.assertEqual(call('/api/state')[1]['rules'][0]['outcome'], '已确认')
                restored = Controller(directory)
                self.assertFalse(restored.due(now)[0])
                self.assertEqual(len(restored.snapshot()['devices']), 2)
                restored.db.close()
                b.close()
                wait_for(lambda: not call('/api/state')[1]['devices'][1]['online'])
                self.assertIsNone(call('/api/state')[1]['devices'][1]['mask'])
                rows, stamp = app.due(datetime(2027, 1, 4, 8, 30))
                app.run_rule(rows[0], stamp)
                self.assertEqual(call('/api/state')[1]['rules'][0]['outcome'], '插排离线')
                self.assertEqual(call('/api/device', {'mac': B, 'name': '卧室'})[0], 200)
                self.assertEqual(call('/api/remove-device', {'mac': B})[0], 200)
                self.assertFalse(call('/api/state')[1]['rules'])
                # Start the real scheduler without a browser open.
                local = datetime.now()
                self.assertEqual(call('/api/rule', dict(mac=A, channel=3, on=True,
                                     clock=local.strftime('%H:%M'), days=127))[0], 200)
                stopped = threading.Event()
                worker = threading.Thread(target=app.schedule, args=(stopped,))
                worker.start()
                try:
                    wait_for(lambda: app.snapshot()['rules'][0]['outcome'] == '已确认')
                    self.assertTrue(a.mask & 8)
                finally:
                    stopped.set()
                    worker.join(6)
            finally:
                a.close()
                if b.sock.fileno() != -1:
                    b.close()
                web.shutdown()
                devices.shutdown()


if __name__ == '__main__':
    unittest.main()
