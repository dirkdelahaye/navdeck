#!/usr/bin/env python3
"""Minimal fake Home Assistant REST + websocket server for tests and manual end-to-end runs.

- POST /api/services/<domain>/<service>   (needs the Bearer token)
- POST /api/webhook/<id>
- GET  /api/states, /api/states/<entity_id> (needs the Bearer token; 404 if no fixture)
- GET  /api/websocket                     (websocket: auth, subscribe_entities with
                                           entity_ids, unsubscribe_events, ping, get_states,
                                           config/{area,device,entity}_registry/list; a state
                                           change is pushed to subscribers at once, in HA's
                                           compressed format)

Every request is recorded and, when not quiet, printed. Entity states come from
fixtures: the built-in office defaults, a JSON file (--fixtures), or changed at
runtime by typing on stdin:

    set climate.office heat temperature=21
    set light.office_ceiling on
    set sensor.office_temperature unavailable
    del light.office_desk_lamp            (-> 404)
    down / up                     (all requests answer 503 and websockets drop / back to normal)
    drop                          (close every websocket; clients should reconnect)
    nows / ws                     (refuse / accept websocket upgrades: REST-only HA)
    list

    python tests/fake_ha.py --port 18123 --token test-token
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from wsclient import OP_TEXT, FrameReader, WSError, accept_key, encode_frame  # noqa: E402

# Realistic office states (shape as returned by GET /api/states/<id>).
OFFICE_FIXTURES: dict[str, dict] = {
    "sensor.office_temperature": {
        "state": "19.0", "attributes": {"unit_of_measurement": "°C", "device_class": "temperature"}},
    "sensor.office_humidity": {
        "state": "54.2", "attributes": {"unit_of_measurement": "%", "device_class": "humidity"}},
    "sensor.pc_power": {
        "state": "14.0", "attributes": {"unit_of_measurement": "W", "device_class": "power"}},
    "climate.office": {
        "state": "off", "attributes": {"temperature": 19, "current_temperature": 20,
                                       "hvac_modes": ["fan_only", "dry", "cool", "heat",
                                                      "heat_cool", "off"]}},
    "light.office_ceiling": {"state": "off", "attributes": {}},
    "light.office_floor_lamp": {"state": "off", "attributes": {"brightness": None}},
    "light.office_desk_lamp": {"state": "off", "attributes": {}},
}


def _compressed(st: dict) -> dict:
    """A state in subscribe_entities' compressed form."""
    out = {"s": st.get("state"), "a": copy.deepcopy(st.get("attributes") or {}),
           "c": "01FAKECONTEXT", "lc": st.get("last_changed", 1700000000.0)}
    return out


class _WSConn:
    """Server side of one websocket (unmasked frames out, masked frames in)."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.reader = FrameReader(sock)
        self.send_lock = threading.Lock()
        self.subs: dict[int, list[str]] = {}

    def send(self, obj: dict) -> None:
        data = encode_frame(OP_TEXT, json.dumps(obj, ensure_ascii=False).encode(), mask=False)
        with self.send_lock:
            self.sock.sendall(data)

    def recv(self) -> dict:
        while True:
            fin, op, payload = self.reader.read_frame()
            if op == 8:
                raise WSError("closed by client")
            if op == OP_TEXT:
                return json.loads(payload)

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def _parse_value(v: str):
    try:
        return json.loads(v)
    except json.JSONDecodeError:
        return v


class FakeHA:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, token: str = "test-token",
                 quiet: bool = True, fixtures: dict[str, dict] | None = None) -> None:
        self.token = token
        self.quiet = quiet
        self.requests: list[dict] = []  # POSTs (service/webhook calls)
        self.state_requests: list[str] = []  # entity ids fetched with GET
        self.unauthorized = 0  # GET /api/states answered 401 (bad token)
        self._status_override: int | None = None
        self.states: dict[str, dict] = copy.deepcopy(fixtures) if fixtures is not None else {}
        # weather.get_forecasts (?return_response): entity -> daily forecast list
        self.forecasts: dict[str, list[dict]] = {}
        self.lock = threading.Lock()
        self.cv = threading.Condition()
        # websocket side
        self.ws_enabled = True  # False: upgrades get a 404 (a proxy without websockets)
        self.ws_connects = 0  # upgrades accepted
        self.ws_auth_ok = 0  # sessions that authenticated
        self.ws_auth_invalid = 0
        self.ws_subscriptions: list[list[str]] = []  # entity_ids of each subscribe_entities
        self.ws_unsubscribes = 0
        self.ws_pings = 0
        # config/{area,device,entity}_registry/list answers (tests/fake_registry.py shape)
        self.registry: dict[str, list[dict]] = {"areas": [], "devices": [], "entities": []}
        self.ws_commands: list[str] = []  # every command type received (read-only checks)
        self._ws_conns: list[_WSConn] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence default access log
                pass

            def _reply(self, status: int, payload) -> None:
                out = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_GET(self):
                if fake.status_override is not None:
                    return self._reply(fake.status_override, {"message": "error"})
                if self.path == "/api/websocket":
                    if not fake.ws_enabled or self.headers.get("Upgrade", "").lower() != "websocket":
                        return self._reply(404, {"message": "not found"})
                    self.close_connection = True
                    return fake._serve_ws(self)
                if self.path == "/api/states":  # every state (the app's entity checks)
                    if self.headers.get("Authorization") != f"Bearer {fake.token}":
                        return self._reply(401, {"message": "unauthorized"})
                    with fake.lock:
                        every = [{"entity_id": e, "attributes": {}, **copy.deepcopy(v)}
                                 for e, v in fake.states.items()]
                    return self._reply(200, every)
                if not self.path.startswith("/api/states/"):
                    return self._reply(404, {"message": "not found"})
                if self.headers.get("Authorization") != f"Bearer {fake.token}":
                    with fake.cv:
                        fake.unauthorized += 1
                        fake.cv.notify_all()
                    return self._reply(401, {"message": "unauthorized"})
                from urllib.parse import unquote
                entity = unquote(self.path[len("/api/states/"):])
                with fake.cv:
                    fake.state_requests.append(entity)
                    fake.cv.notify_all()
                with fake.lock:
                    st = copy.deepcopy(fake.states.get(entity))
                if st is None:
                    return self._reply(404, {"message": "Entity not found."})
                st.setdefault("entity_id", entity)
                st.setdefault("attributes", {})
                self._reply(200, st)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw) if raw else None
                except json.JSONDecodeError:
                    body = {"_invalid": raw.decode("utf-8", "replace")}
                rec = {"path": self.path, "auth": self.headers.get("Authorization"),
                       "content_type": self.headers.get("Content-Type"), "body": body}
                status = fake._status_for(rec)
                rec["status"] = status
                with fake.cv:
                    fake.requests.append(rec)
                    fake.cv.notify_all()
                if not fake.quiet:
                    shown = {k: v for k, v in rec.items() if k != "auth"}
                    shown["auth"] = "Bearer ***" if rec["auth"] else None
                    print(f"[fake-ha] {json.dumps(shown, ensure_ascii=False)}", file=sys.stderr,
                          flush=True)
                if status == 200 and self.path.startswith(
                        "/api/services/weather/get_forecasts?return_response"):
                    ents = (body or {}).get("entity_id", [])
                    ents = [ents] if isinstance(ents, str) else ents
                    with fake.lock:
                        resp = {e: {"forecast": copy.deepcopy(fake.forecasts.get(e, []))}
                                for e in ents}
                    return self._reply(200, {"changed_states": [], "service_response": resp})
                self._reply(status, [] if status == 200 else {"message": "error"})

        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://{host}:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def _status_for(self, rec: dict) -> int:
        if self.status_override is not None:
            return self.status_override
        if rec["path"].startswith("/api/services/"):
            parts = rec["path"].split("/")
            if len(parts) != 5:
                return 404
            return 200 if rec["auth"] == f"Bearer {self.token}" else 401
        if rec["path"].startswith("/api/webhook/"):
            return 200
        return 404

    @property
    def status_override(self) -> int | None:
        """Answer every request with this HTTP status (``None`` = normal). Setting it also
        drops open websockets and refuses new ones: HA (or the path to it) is gone."""
        return self._status_override

    @status_override.setter
    def status_override(self, code: int | None) -> None:
        self._status_override = code
        if code is not None:
            self.drop_ws()

    # -- websocket ------------------------------------------------------------
    def _serve_ws(self, handler: BaseHTTPRequestHandler) -> None:
        key = handler.headers.get("Sec-WebSocket-Key", "")
        handler.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                             "Connection: Upgrade\r\nSec-WebSocket-Accept: "
                             f"{accept_key(key)}\r\n\r\n").encode())
        handler.wfile.flush()
        conn = _WSConn(handler.connection)
        with self.cv:
            self.ws_connects += 1
            self.cv.notify_all()
        try:
            conn.send({"type": "auth_required", "ha_version": "2026.11.0"})
            auth = conn.recv()
            if auth.get("type") != "auth" or auth.get("access_token") != self.token:
                conn.send({"type": "auth_invalid", "message": "Invalid access token or password"})
                with self.cv:
                    self.ws_auth_invalid += 1
                    self.cv.notify_all()
                return
            conn.send({"type": "auth_ok", "ha_version": "2026.11.0"})
            with self.cv:
                self.ws_auth_ok += 1
                self._ws_conns.append(conn)
                self.cv.notify_all()
            while True:
                msg = conn.recv()
                mid, kind = msg.get("id"), msg.get("type")
                with self.cv:
                    self.ws_commands.append(str(kind))
                reg = {"config/area_registry/list": "areas",
                       "config/device_registry/list": "devices",
                       "config/entity_registry/list": "entities"}
                if kind in reg:
                    with self.lock:
                        res = copy.deepcopy(self.registry.get(reg[kind], []))
                    conn.send({"id": mid, "type": "result", "success": True, "result": res})
                elif kind == "get_states":
                    with self.lock:
                        res = [{"entity_id": e, **copy.deepcopy(v)} for e, v in self.states.items()]
                    conn.send({"id": mid, "type": "result", "success": True, "result": res})
                elif kind == "subscribe_entities":
                    ents = list(msg.get("entity_ids") or [])
                    with self.lock:
                        conn.subs[mid] = ents
                        initial = {e: _compressed(self.states[e]) for e in ents if e in self.states}
                        # result + initial event under the lock: no change slips in between
                        conn.send({"id": mid, "type": "result", "success": True, "result": None})
                        conn.send({"id": mid, "type": "event", "event": {"a": initial}})
                    with self.cv:
                        self.ws_subscriptions.append(ents)
                        self.cv.notify_all()
                elif kind == "unsubscribe_events":
                    with self.lock:
                        ok = conn.subs.pop(msg.get("subscription"), None) is not None
                    conn.send({"id": mid, "type": "result", "success": ok, "result": None})
                    with self.cv:
                        self.ws_unsubscribes += 1
                        self.cv.notify_all()
                elif kind == "ping":
                    conn.send({"id": mid, "type": "pong"})
                    with self.cv:
                        self.ws_pings += 1
                        self.cv.notify_all()
                else:
                    conn.send({"id": mid, "type": "result", "success": False,
                               "error": {"code": "unknown_command", "message": "Unknown command."}})
        except (WSError, OSError, ValueError):
            pass
        finally:
            with self.cv:
                if conn in self._ws_conns:
                    self._ws_conns.remove(conn)
                self.cv.notify_all()
            conn.close()

    def _push(self, entity: str, diff: dict) -> None:
        """Send one change to every subscription watching ``entity`` (call under self.lock)."""
        for conn in list(self._ws_conns):
            for sid, ents in list(conn.subs.items()):
                if entity in ents:
                    try:
                        conn.send({"id": sid, "type": "event", "event": diff})
                    except OSError:
                        pass

    def drop_ws(self) -> None:
        """Close every open websocket (as a HA restart or a network blip would)."""
        with self.cv:
            conns = list(self._ws_conns)
        for c in conns:
            c.close()

    def ws_clients(self) -> int:
        with self.cv:
            return len(self._ws_conns)

    def wait_ws(self, cond, timeout: float = 5.0) -> bool:
        """Wait until ``cond(self)`` is true (checked whenever websocket state changes)."""
        with self.cv:
            return self.cv.wait_for(lambda: cond(self), timeout)

    # -- fixtures -------------------------------------------------------------
    def set_state(self, entity: str, state: str, **attributes) -> None:
        """Set an entity's state; attributes are merged into the existing ones.
        Websocket subscribers get the change at once (``c`` diff, or ``a`` if it is new)."""
        with self.lock:
            new = entity not in self.states
            cur = self.states.setdefault(entity, {"state": state, "attributes": {}})
            old_state = cur["state"]
            cur["state"] = state
            cur.setdefault("attributes", {}).update(attributes)
            now = time.time()
            if new:
                cur["last_changed"] = now
                self._push(entity, {"a": {entity: _compressed(cur)}})
            else:
                plus: dict = {}
                if state != old_state:
                    plus["s"] = state
                    plus["lc"] = cur["last_changed"] = now
                else:
                    plus["lu"] = now
                if attributes:
                    plus["a"] = dict(attributes)
                self._push(entity, {"c": {entity: {"+": plus}}})

    def remove_state(self, entity: str) -> None:
        with self.lock:
            if self.states.pop(entity, None) is not None:
                self._push(entity, {"r": [entity]})

    # -- lifecycle --------------------------------------------------------------
    def start(self) -> "FakeHA":
        self.thread.start()
        return self

    def close(self) -> None:
        self.ws_enabled = False
        self.drop_ws()
        self.httpd.shutdown()
        self.httpd.server_close()

    def wait_for(self, n: int, timeout: float = 5.0) -> bool:
        with self.cv:
            return self.cv.wait_for(lambda: len(self.requests) >= n, timeout)

    def wait_state_polls(self, n: int, timeout: float = 5.0) -> bool:
        with self.cv:
            return self.cv.wait_for(lambda: len(self.state_requests) >= n, timeout)

    # -- stdin commands -----------------------------------------------------------
    def command(self, line: str) -> None:
        parts = line.split()
        if not parts:
            return
        cmd, args = parts[0], parts[1:]
        if cmd == "set" and len(args) >= 2:
            attrs = dict(a.split("=", 1) for a in args[2:] if "=" in a)
            self.set_state(args[0], args[1], **{k: _parse_value(v) for k, v in attrs.items()})
            print(f"[fake-ha] {args[0]} = {self.states[args[0]]}", file=sys.stderr, flush=True)
        elif cmd == "del" and args:
            self.remove_state(args[0])
            print(f"[fake-ha] removed {args[0]}", file=sys.stderr, flush=True)
        elif cmd == "down":
            self.status_override = 503  # drops the websockets too
            print("[fake-ha] answering 503", file=sys.stderr, flush=True)
        elif cmd == "drop":
            self.drop_ws()
            print("[fake-ha] websockets dropped", file=sys.stderr, flush=True)
        elif cmd in ("nows", "ws"):
            self.ws_enabled = cmd == "ws"
            if not self.ws_enabled:
                self.drop_ws()
            print(f"[fake-ha] websocket {'on' if self.ws_enabled else 'off'}", file=sys.stderr,
                  flush=True)
        elif cmd == "up":
            self.status_override = None
            print("[fake-ha] back to normal", file=sys.stderr, flush=True)
        elif cmd == "list":
            with self.lock:
                for e, st in sorted(self.states.items()):
                    print(f"[fake-ha] {e} = {st['state']} {st.get('attributes', {})}",
                          file=sys.stderr, flush=True)
        else:
            print("[fake-ha] commands: set <entity> <state> [attr=value ...] | del <entity> | "
                  "down | up | drop | nows | ws | list", file=sys.stderr, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Fake Home Assistant REST + websocket API")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8123)
    ap.add_argument("--token", default="test-token", help="token the fake accepts (test value)")
    ap.add_argument("--fixtures", help="JSON file {entity_id: {state, attributes}} "
                                       "(default: built-in office states)")
    args = ap.parse_args()
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
    fixtures = OFFICE_FIXTURES
    if args.fixtures:
        with open(args.fixtures, encoding="utf-8") as f:
            fixtures = json.load(f)
    ha = FakeHA(args.host, args.port, args.token, quiet=False, fixtures=fixtures).start()
    print(f"[fake-ha] listening on {ha.url} with {len(ha.states)} entities "
          "(type 'help'; Ctrl+C to stop)", file=sys.stderr, flush=True)
    try:
        for line in sys.stdin:
            ha.command(line)
        ha.thread.join()  # stdin closed (e.g. started in background): keep serving
    except KeyboardInterrupt:
        pass
    finally:
        ha.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
