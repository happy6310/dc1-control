"""Local controller for stock Phicomm DC1 strips. Uses only Python's standard library."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime
import hmac
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parent
VERSION = '1.2.8'


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def device_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:[a-fA-F\d]{2}:){5}[a-fA-F\d]{2}', value):
        raise Problem('请输入完整的 MAC 地址，例如 AA:BB:CC:DD:EE:FF')
    return value.upper()


def target(data):
    channel, on = data.get('channel'), data.get('on')
    if type(channel) is not int or not 0 <= channel <= 3 or type(on) is not bool:
        raise Problem('请选择开关和操作')
    return channel, on


class Frames:
    """DC1 firmware can split or concatenate JSON objects on the TCP stream."""
    def __init__(self, sock):
        self.sock = sock
        self.buffer = b''

    def read(self, deadline):
        while True:
            self.buffer = self.buffer.lstrip(b' \r\n\t\0')
            if self.buffer:
                try:
                    raw = self.buffer.decode()
                    obj, end = json.JSONDecoder().raw_decode(raw)
                    if not isinstance(obj, dict):
                        raise ValueError('expected object')
                    self.buffer = self.buffer[len(raw[:end].encode()):]
                    return obj
                except (json.JSONDecodeError, UnicodeDecodeError):
                    pass
            left = deadline - time.monotonic()
            if left <= 0 or len(self.buffer) >= 8192:
                raise OSError('DC1 response timeout or oversized frame')
            self.sock.settimeout(left)
            part = self.sock.recv(4096)
            if not part:
                raise OSError('DC1 disconnected')
            self.buffer += part


class Strip:
    def __init__(self, sock, ip):
        self.sock, self.ip = sock, ip
        self.frames = Frames(sock)
        self.lock = threading.Lock()
        self.mac = None
        self.report = None

    def send(self, action, params):
        body = dict(action=action, params=params, uuid=self.mac, auth='')
        self.sock.sendall(json.dumps(body, separators=(',', ':')).encode() + b'\n')

    def query(self):
        self.send('datapoint', {})
        deadline = time.monotonic() + 5
        while True:
            packet = self.frames.read(deadline)
            if packet.get('msg') != 'get datapoint success' or str(packet.get('uuid')).upper() != self.mac:
                continue
            result = packet.get('result')
            bits = str(result.get('status')) if isinstance(result, dict) else ''
            if not re.fullmatch('[01]{1,4}', bits):
                raise OSError('invalid DC1 status')
            mask = int(bits, 2)
            self.report = (mask, int(time.time()))
            return mask

    def switch(self, channel, on):
        with self.lock:
            current = self.query()
            bit = 1 << channel
            desired = current | bit if on else current & ~bit
            if desired == current:
                return
            # Stock firmware uses binary digits encoded as a decimal JSON number.
            self.send('datapoint=', {'status': int(format(desired, 'b'))})
            for _ in range(3):
                if bool(self.query() & bit) == on:
                    return
                time.sleep(0.15)
            raise Problem('插排已回报，但目标开关未达到设定状态', 409)


class Controller:
    def __init__(self, directory):
        self.lock = threading.RLock()
        self.directory = directory
        self.live = {}
        self.last = {}
        self.db = sqlite3.connect(directory / 'devices.db', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS devices(mac TEXT PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS rules(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mac TEXT NOT NULL REFERENCES devices(mac) ON DELETE CASCADE,
                channel INTEGER NOT NULL, action INTEGER NOT NULL, days INTEGER NOT NULL,
                clock TEXT NOT NULL, last_run TEXT, outcome TEXT
            );
        """)

        with self.transaction() as db:
            columns = {r['name'] for r in db.execute('PRAGMA table_info(devices)')}
            if 'outlets' not in columns:
                db.execute("ALTER TABLE devices ADD COLUMN outlets TEXT NOT NULL DEFAULT '[\"\",\"\",\"\"]'")
            db.execute('CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute("INSERT OR IGNORE INTO settings VALUES('retention_days','30')")
            db.execute("INSERT OR IGNORE INTO settings VALUES('password_required','true')")
        self.prune_logs()

    def settings(self):
        with self.lock:
            values = dict(self.db.execute('SELECT key,value FROM settings'))
        return dict(retention_days=int(values['retention_days']),
                    password_required=values['password_required'] == 'true')

    def prune_logs(self):
        cutoff = datetime.fromtimestamp(time.time() - self.settings()['retention_days'] * 86400).date().isoformat()
        for path in self.directory.glob('operations-????-??-??.jsonl'):
            if path.name[11:21] < cutoff:
                path.unlink(missing_ok=True)

    def audit(self, action, outcome, **details):
        with self.lock:
            self.prune_logs()
            record = dict(time=datetime.now().astimezone().isoformat(timespec='seconds'),
                          action=action, outcome=outcome, **details)
            path = self.directory / ('operations-' + datetime.now().date().isoformat() + '.jsonl')
            with path.open('a', encoding='utf-8') as output:
                output.write(json.dumps(record, ensure_ascii=False) + '\n')

    def logs(self):
        with self.lock:
            self.prune_logs()
            records = []
            for path in sorted(self.directory.glob('operations-????-??-??.jsonl'), reverse=True):
                from collections import deque
                with path.open(encoding='utf-8') as stream:
                    tail = deque(stream, maxlen=200)
                records.extend(json.loads(line) for line in reversed(tail))
                if len(records) >= 200:
                    break
            return records[:200]

    def configure(self, data):
        days, required = data.get('retention_days'), data.get('password_required')
        password = data.get('password', '')
        if type(days) is not int or not 1 <= days <= 3650 or type(required) is not bool:
            raise Problem('日志保留天数应为 1 至 3650 天')
        if not isinstance(password, str) or password and (not 8 <= len(password) <= 128 or password != password.strip() or '\n' in password or '\r' in password):
            raise Problem('密码长度应为 8 至 128 个字符')
        with self.transaction() as db:
            if password:
                path = self.directory / 'password'
                temporary = self.directory / 'password.new'
                with temporary.open('w', encoding='utf-8') as output:
                    output.write(password + '\n')
                temporary.chmod(0o600)
                temporary.replace(path)
            db.execute("UPDATE settings SET value=? WHERE key='retention_days'", (str(days),))
            db.execute("UPDATE settings SET value=? WHERE key='password_required'", ('true' if required else 'false',))
        self.audit('settings', '已保存', retention_days=days, password_required=required)

    @contextmanager
    def transaction(self):
        with self.lock:
            nested = self.db.in_transaction
            if nested:
                yield self.db
            else:
                with self.db:
                    yield self.db

    def snapshot(self):
        hostnames = {}
        try:
            for line in Path('/tmp/dhcp.leases').read_text().splitlines():
                fields = line.split()
                if len(fields) >= 4 and fields[1] != '*':
                    hostnames[fields[1].upper()] = fields[3]
        except OSError:
            pass
        with self.transaction() as db:
            devices = []
            for d in db.execute('SELECT * FROM devices ORDER BY name, mac'):
                strip = self.live.get(d['mac'])
                report = strip.report if strip else self.last.get(d['mac'])
                fresh = bool(strip and report and time.time() - report[1] < 15)
                devices.append(dict(d, hostname=hostnames.get(d['mac'], ''), outlets=json.loads(d['outlets']), ip=strip.ip if strip else None, online=fresh,
                                    mask=report[0] if fresh else None, seen=report[1] if report else None))
            known = {d['mac'] for d in devices}
            nearby = [dict(mac=k, hostname=hostnames.get(k, ''), ip=s.ip) for k, s in self.live.items() if k not in known]
            rules = [dict(r) for r in db.execute('SELECT * FROM rules ORDER BY clock, id')]
        return dict(devices=devices, nearby=nearby, rules=rules, localtime=time.strftime('%H:%M %Z'), settings=self.settings(), version=VERSION)

    def registered(self, mac):
        if not self.db.execute('SELECT 1 FROM devices WHERE mac=?', (mac,)).fetchone():
            raise Problem('请先添加这台插排', 404)

    def switch(self, mac, channel, on, source="manual"):
        with self.lock:
            self.registered(mac)
            strip = self.live.get(mac)
        outcome = '已确认'
        try:
            if not strip:
                raise Problem('插排离线', 409)
            try:
                strip.switch(channel, on)
            except OSError:
                strip.sock.close()
                raise Problem('连接中断，开关状态待插排重新上报', 409)
        except Problem as exc:
            outcome = str(exc)
            raise
        finally:
            with self.lock:
                row = self.db.execute('SELECT name,outlets FROM devices WHERE mac=?', (mac,)).fetchone()
            names = json.loads(row['outlets']) if row else ['', '', '']
            self.audit('switch', outcome, source=source, mac=mac,
                       device=row['name'] if row else mac, channel=channel,
                       outlet='总开关' if channel == 0 else names[channel-1] or '插孔 ' + str(channel),
                       on=on)

    def change(self, path, data):
        if path == '/api/import':
            if data.get('format') != 'dc1-config-v1' or not isinstance(data.get('devices'), list) or not isinstance(data.get('rules'), list):
                raise Problem('配置文件格式无效')
            with self.transaction() as db:
                backup = self.directory / ('backup-' + str(time.time_ns()) + '.sqlite3')
                with sqlite3.connect(backup) as destination:
                    self.db.backup(destination)
                backup.chmod(0o600)
                db.execute('SAVEPOINT config_import')
                try:
                    db.execute('DELETE FROM rules')
                    db.execute('DELETE FROM devices')
                    for device in data['devices']:
                        self.change_data('/api/device', device)
                    for rule in data['rules']:
                        self.change_data('/api/rule', dict(rule, on=bool(rule.get('action'))))
                    days = data.get('settings', {}).get('retention_days', 30)
                    if type(days) is not int or not 1 <= days <= 3650:
                        raise Problem('日志保留天数无效')
                    db.execute("UPDATE settings SET value=? WHERE key='retention_days'", (str(days),))
                    db.execute('RELEASE config_import')
                except Exception:
                    db.execute('ROLLBACK TO config_import')
                    db.execute('RELEASE config_import')
                    raise
            self.audit('import', '已导入配置')
            return
        if path == '/api/settings':
            self.configure(data)
            return
        self.change_data(path, data)
        if path != '/api/switch':
            safe = {key: value for key, value in data.items() if key != 'password'}
            self.audit(path[len('/api/'):], '已保存', details=safe)

    def change_data(self, path, data):
        if path == '/api/remove-rule':
            with self.transaction() as db:
                db.execute('DELETE FROM rules WHERE id=?', (data.get('id'),))
            return
        mac = device_id(data.get('mac'))
        if path == '/api/switch':
            self.switch(mac, *target(data))
            return
        with self.transaction() as db:
            if path == '/api/device':
                name = data.get('name')
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 48:
                    raise Problem('名称长度应为 1 至 48 个字符')
                outlets = data.get('outlets')
                if outlets is not None:
                    if not isinstance(outlets, list) or len(outlets) != 3 or any(not isinstance(n, str) or len(n.strip()) > 48 for n in outlets):
                        raise Problem('请填写三个插孔名称，每个最多 48 个字符')
                db.execute('INSERT INTO devices(mac,name) VALUES(?,?) ON CONFLICT(mac) DO UPDATE SET name=excluded.name', (mac, name.strip()))
                if outlets is not None:
                    db.execute('UPDATE devices SET outlets=? WHERE mac=?',
                               (json.dumps([n.strip() for n in outlets], ensure_ascii=False), mac))
                return
            self.registered(mac)
            if path == '/api/outlet':
                channel, name = data.get('channel'), data.get('name')
                if type(channel) is not int or not 1 <= channel <= 3 or not isinstance(name, str) or len(name.strip()) > 48:
                    raise Problem('请选择插孔 1 至 3，名称最多 48 个字符')
                row = db.execute('SELECT outlets FROM devices WHERE mac=?', (mac,)).fetchone()
                outlets = json.loads(row['outlets'])
                outlets[channel - 1] = name.strip()
                db.execute('UPDATE devices SET outlets=? WHERE mac=?', (json.dumps(outlets, ensure_ascii=False), mac))
            elif path == '/api/remove-device':
                db.execute('DELETE FROM devices WHERE mac=?', (mac,))
            elif path == '/api/rule':
                channel, on = target(data)
                days, clock = data.get('days'), data.get('clock')
                if type(days) is not int or not 1 <= days <= 127 or not isinstance(clock, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', clock):
                    raise Problem('请选择星期和时间')
                overlap = db.execute('SELECT 1 FROM rules WHERE mac=? AND channel=? AND clock=? AND (days & ?)!=0',
                                     (mac, channel, clock, days)).fetchone()
                if overlap:
                    raise Problem('同一插孔在此时间已有任务', 409)
                db.execute('INSERT INTO rules(mac,channel,action,days,clock) VALUES(?,?,?,?,?)',
                           (mac, channel, on, days, clock))
            else:
                raise Problem('找不到此操作', 404)

    def due(self, now):
        stamp = now.strftime('%Y-%m-%d %H:%M')
        with self.transaction() as db:
            rows = db.execute("""SELECT * FROM rules WHERE clock=? AND (days & ?)!=0
                                 AND (last_run IS NULL OR last_run!=?) ORDER BY id""",
                              (stamp[-5:], 1 << now.weekday(), stamp)).fetchall()
            db.executemany("UPDATE rules SET last_run=?, outcome='待确认' WHERE id=?",
                           [(stamp, r['id']) for r in rows])
        return rows, stamp

    def run_rule(self, rule, stamp):
        try:
            with self.lock:
                if not self.db.execute('SELECT 1 FROM rules WHERE id=? AND last_run=?', (rule['id'], stamp)).fetchone():
                    return
            self.switch(rule['mac'], rule['channel'], bool(rule['action']), source='schedule')
            outcome = '已确认'
        except Problem as exc:
            outcome = str(exc)
        with self.transaction() as db:
            db.execute('UPDATE rules SET outcome=? WHERE id=? AND last_run=?', (outcome, rule['id'], stamp))

    def schedule(self, stopped):
        previous = ''
        with ThreadPoolExecutor(max_workers=8) as pool:
            while not stopped.is_set():
                now = datetime.now()
                minute = now.strftime('%Y-%m-%d %H:%M')
                if minute != previous:
                    self.prune_logs()
                    rules, stamp = self.due(now)
                    for rule in rules:
                        pool.submit(self.run_rule, rule, stamp)
                    previous = minute
                stopped.wait(0.5)


class DeviceHandler(socketserver.BaseRequestHandler):
    def handle(self):
        strip = Strip(self.request, self.client_address[0])
        app = self.server.app
        try:
            first = strip.frames.read(time.monotonic() + 8)
            if first.get('action') != 'activate=' or not isinstance(first.get('params'), dict):
                return
            strip.mac = device_id(first['params'].get('mac'))
            with strip.lock:
                strip.query()
            with app.lock:
                old = app.live.get(strip.mac)
                if old:
                    old.sock.close()
                app.live[strip.mac] = strip
            while True:
                time.sleep(2)
                with strip.lock:
                    strip.query()
        except (OSError, Problem, ValueError):
            pass
        finally:
            with app.lock:
                if app.live.get(strip.mac) is strip:
                    del app.live[strip.mac]
                    if strip.report and app.db.execute('SELECT 1 FROM devices WHERE mac=?', (strip.mac,)).fetchone():
                        app.last[strip.mac] = strip.report


class DeviceServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class WebHandler(BaseHTTPRequestHandler):
    def reply(self, status, content, mime='application/json; charset=utf-8'):
        if not isinstance(content, bytes):
            content = json.dumps(content, ensure_ascii=False).encode()
        self.send_response(status)
        if status == 401:
            self.send_header('WWW-Authenticate', 'Basic realm="DC1", charset="UTF-8"')
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.end_headers()
        self.wfile.write(content)

    def authenticated(self):
        app = self.server.app
        if not app.settings()['password_required']:
            return True
        password = app.directory / 'password'
        expected = b'Basic ' + base64.b64encode(('dc1:' + password.read_text().strip()).encode()) if password.exists() else self.server.auth
        if hmac.compare_digest(self.headers.get('Authorization', '').encode(), expected):
            return True
        self.reply(401, {'error': '请使用 DC1 专用账号登录'})
        return False

    def do_GET(self):
        if not self.authenticated():
            return
        if self.path == '/':
            self.reply(200, self.server.page, 'text/html; charset=utf-8')
        elif self.path == '/api/logs':
            self.reply(200, {'logs': self.server.app.logs()})
        elif self.path == '/api/state':
            self.reply(200, self.server.app.snapshot())
        elif self.path == '/api/config':
            with self.server.app.transaction() as db:
                self.reply(200, {'format':'dc1-config-v1', 'devices':[dict(r, outlets=json.loads(r['outlets'])) for r in db.execute('SELECT mac,name,outlets FROM devices')], 'rules':[dict(r) for r in db.execute('SELECT mac,channel,action,days,clock FROM rules')], 'settings':{'retention_days':self.server.app.settings()['retention_days']}})
        else:
            self.reply(404, {})

    def do_POST(self):
        if not self.authenticated():
            return
        try:
            if self.headers.get('X-DC1') != '1' or self.headers.get_content_type() != 'application/json':
                raise Problem('请求格式无效', 403)
            size = int(self.headers.get('Content-Length', 0))
            if not 1 <= size <= 262144:
                raise Problem('请求长度无效')
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise Problem('请求无效')
            self.server.app.change(self.path, data)
            self.reply(200, {'ok': True})
        except Problem as exc:
            self.reply(exc.status, {'error': str(exc)})
        except (ValueError, TypeError, sqlite3.ProgrammingError):
            self.reply(400, {'error': '请求格式无效'})
        except sqlite3.Error:
            logging.exception('DC1 database error')
            self.reply(500, {'error': '保存失败，请检查存储空间'})

    def log_message(self, fmt, *args):
        if len(args) < 2 or str(args[1]) not in ('200', '401'):
            super().log_message(fmt, *args)


def open_web(stack, host, port, app, auth, page):
    web = stack.enter_context(ThreadingHTTPServer((host, port), WebHandler))
    web.app, web.auth, web.page = app, auth, page
    return web


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['serve', 'setup'])
    parser.add_argument('--data', type=Path, default=Path('/etc/dc1-control'))
    parser.add_argument('--lan', help='IPv4 address on the device LAN')
    parser.add_argument('--device-port', type=int, default=8000)
    parser.add_argument('--web-port', type=int, default=8788)
    parser.add_argument('--lan-web', action='store_true', help='also serve the panel on the device LAN IPv4 address')
    args = parser.parse_args()
    os.umask(0o077)
    args.data.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = args.data / 'password'
    if args.command == 'setup':
        if not key.exists():
            with key.open('x') as file:
                file.write(secrets.token_urlsafe(24) + '\n')
        print('账号 dc1\n密码 ' + key.read_text().strip())
        return
    if not key.is_file() or not key.read_text().strip():
        parser.error('请先运行 setup 初始化账号')
    if not args.lan or ipaddress.IPv4Address(args.lan).is_unspecified:
        parser.error('--lan 需要指定设备网络的本机 IPv4 地址')
    app = Controller(args.data)
    auth = b'Basic ' + base64.b64encode(('dc1:' + key.read_text().strip()).encode())
    with ExitStack() as stack:
        devices = stack.enter_context(DeviceServer((args.lan, args.device_port), DeviceHandler))
        devices.app = app
        page = (ROOT / 'index.html').read_bytes()
        web = open_web(stack, '127.0.0.1', args.web_port, app, auth, page)
        if args.lan_web and args.lan != '127.0.0.1':
            try:
                mobile = open_web(stack, args.lan, args.web_port, app, auth, page)
            except OSError as exc:
                logging.error('DC1 手机页面监听 %s:%d 失败: %s', args.lan, args.web_port, exc)
            else:
                threading.Thread(target=mobile.serve_forever, daemon=True).start()
                stack.callback(mobile.shutdown)
        threading.Thread(target=devices.serve_forever, daemon=True).start()
        stopped = threading.Event()
        scheduler = threading.Thread(target=app.schedule, args=(stopped,), daemon=True)
        scheduler.start()
        try:
            web.serve_forever()
        finally:
            stopped.set()
            devices.shutdown()
            scheduler.join()


if __name__ == '__main__':
    main()
