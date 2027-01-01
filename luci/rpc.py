#!/usr/bin/python3
"""rpcd executable plugin for the authenticated LuCI DC1 view."""
import base64
import http.client
import json
from pathlib import Path
import sys

ACTIONS = {"device", "remove-device", "rule", "remove-rule", "switch", "settings", "outlet", "import"}


def invoke(method, params):
    action = params.get("action") if method == "change" else method
    payload = None
    if method == "change":
        if action not in ACTIONS:
            return {"error": "无效操作"}
        payload = params["payload"].encode()
        if len(payload) > 262144 or not isinstance(json.loads(payload), dict):
            return {"error": "请求格式无效"}
    password = Path("/etc/dc1-control/password").read_text().strip()
    token = base64.b64encode(("dc1:" + password).encode()).decode()
    conn = http.client.HTTPConnection("127.0.0.1", 8788, timeout=25)
    try:
        conn.request("POST" if payload is not None else "GET", "/api/" + action, payload,
                     {"Authorization": "Basic " + token, "X-DC1": "1", "Content-Type": "application/json"})
        response = conn.getresponse()
        return json.loads(response.read())
    finally:
        conn.close()


def main():
    if sys.argv[1:] == ["list"]:
        return {"state": {}, "logs": {}, "change": {"action": "String", "payload": "String"}}
    if sys.argv[1:] not in (["call", "state"], ["call", "logs"], ["call", "change"]):
        return {"error": "无效调用"}
    try:
        return invoke(sys.argv[2], json.load(sys.stdin))
    except (OSError, http.client.HTTPException):
        return {"error": "无法连接 DC1 控制服务，请检查服务状态"}
    except (KeyError, TypeError, ValueError, AttributeError):
        return {"error": "请求格式无效"}


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False))
