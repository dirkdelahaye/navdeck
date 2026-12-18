#!/usr/bin/env python3
"""Mock deck: a TCP server that emits NDJSON button events.

Stands in for the deck binary (device-local 127.0.0.1:7070) so the bridge can
be tested without the TomTom. Every connected client gets every event.
Lines the bridge sends back (contract v2: {"type":"tile",...} and
{"type":"state",...}) are printed and kept as the current tile/state view.
With a ``hello`` dict it also plays the deck's side of the handshake: that line goes out
first on every connection, and ``settings``/``play_sound`` are recorded (``sound_settings``,
``language``, ``played``) the way the Android deck applies them.

Layouts (protocol v3, docs/layouts.md): with hello=True (--hello) the mock
greets every client with {"type":"hello",...} (its current layout + caps) and
answers a {"type":"layout",...} push with {"type":"layout_ack",...}, keeping the
layout in --layout-file so it survives a restart, like the real deck. Without
it, it behaves like an old deck app: layouts ignored.

Commands (interactive on stdin, or one per line in a --script file):
    b3                 tap: press, short pause, release
    b3 press           single press event
    b3 release         single release event
    b3 hold 1.5        press, wait 1.5 s, release
    sleep 0.5          pause
    raw <text>         send <text> verbatim as one line (test bad input)
    drop               close all client connections (simulate USB unplug)
    wait               block until a client is connected
    clients            show the number of connected clients
    show               print the current tiles and button states
    quit               stop the server

Examples:
    python mock_device.py                         # interactive
    python mock_device.py --sequence b0,b1,b5 --interval 1 --repeat 0
    python mock_device.py --script demo.txt
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

TAP_MS = 80

DEFAULT_CAPS = {"screen": [480, 272], "density": 160, "orientation": "landscape",
                "max_rows": 3, "max_cols": 6, "min_key_px": 56,
                "styles": ["key", "step_up", "step_down"], "pickers": True, "langs": ["en", "nl"]}


class MockDevice:
    def __init__(self, host: str = "127.0.0.1", port: int = 7070, quiet: bool = False,
                 hello: dict | bool | None = None, *, layouts: bool | None = None,
                 caps: dict | None = None, layout_file: Path | None = None,
                 refuse: str = "") -> None:
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform != "win32":  # on Windows SO_REUSEADDR allows port stealing
            self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((host, port))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        self.host = host
        self.quiet = quiet
        self.clients: list[socket.socket] = []
        self.lock = threading.Lock()
        self.client_event = threading.Event()
        self.stopped = threading.Event()
        self.sent: list[dict] = []
        self.received: list[dict] = []  # every host->deck message, in order
        self.tiles: dict[str, str] = {}
        self.states: dict[str, bool] = {}
        # hello: a dict is sent verbatim as the first line (sound picker tests); True = a
        # layout-capable deck's hello (layout/rev/caps, built per connection). layouts=True
        # with a dict merges the dict into that hello.
        self.hello = hello if isinstance(hello, dict) else None
        self.sound_settings: dict[str, str] = {}
        self.haptics: bool | None = None  # last settings.haptics (the mock can't vibrate)
        self.language: str | None = None  # the deck's own UI language, from ``settings``
        self.played: list[str] = []
        self.volume: int | None = None  # from ``settings.volume``; reported back like the deck
        self.recv_cv = threading.Condition()
        # layouts (protocol v3)
        self.layouts_enabled = (hello is True) if layouts is None else layouts
        self.hello_enabled = bool(hello) or self.layouts_enabled
        self.caps = dict(DEFAULT_CAPS) if caps is None else caps
        self.layout_file = layout_file
        self.refuse = refuse  # non-empty: answer every layout push with ok=false and this error
        self.layout: dict | None = None  # the last accepted {"type":"layout",...} message
        if layout_file is not None and layout_file.exists():
            try:
                self.layout = json.loads(layout_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.layout = None
        self.thread = threading.Thread(target=self._accept, name="mock-accept", daemon=True)

    # -- server -----------------------------------------------------------
    def start(self) -> "MockDevice":
        self.thread.start()
        self._say(f"mock device listening on {self.host}:{self.port}")
        return self

    def close(self) -> None:
        self.stopped.set()
        self.drop()
        try:
            # Linux: close() alone doesn't wake the thread blocked in accept(), so the port
            # would keep listening (and stay bound); shutdown() does. Windows: close() suffices.
            self.srv.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.srv.close()
        except OSError:
            pass

    def _say(self, msg: str) -> None:
        if not self.quiet:
            print(f"[mock] {msg}", file=sys.stderr, flush=True)

    def _accept(self) -> None:
        while not self.stopped.is_set():
            try:
                conn, addr = self.srv.accept()
            except OSError:
                return
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if self.hello_enabled:
                self._send_to(conn, self.hello_message())
            with self.lock:
                self.clients.append(conn)
                self.client_event.set()
            self._say(f"client connected {addr[0]}:{addr[1]}")
            threading.Thread(target=self._reader, args=(conn,), name="mock-reader",
                             daemon=True).start()

    @property
    def layout_id(self) -> str:
        return str((self.layout or {}).get("id", ""))

    @property
    def layout_rev(self) -> str:
        return str((self.layout or {}).get("rev", ""))

    def hello_message(self) -> dict:
        if not self.layouts_enabled:
            return dict(self.hello or {})
        msg = dict(self.hello or {})
        caps = dict(msg.get("caps") or {})
        caps.update(self.caps)
        msg.update({"type": "hello", "app": msg.get("app", "mock"), "app_version": "0",
                    "proto": 3, "layout": self.layout_id, "rev": self.layout_rev, "caps": caps})
        return msg

    def _send_to(self, conn: socket.socket, msg: dict) -> None:
        try:
            conn.sendall((json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
                          + "\n").encode("utf-8"))
        except OSError:
            pass

    def _on_layout(self, msg: dict) -> dict:
        ack = {"type": "layout_ack", "id": msg.get("id"), "rev": msg.get("rev")}
        spec = msg.get("spec")
        if self.refuse:
            return {**ack, "ok": False, "error": self.refuse}
        if not isinstance(spec, dict) or not isinstance(spec.get("items"), list):
            return {**ack, "ok": False, "error": "no spec"}
        self.layout = msg
        if self.layout_file is not None:  # persisted like the deck's files/layout.json
            tmp = self.layout_file.with_name(self.layout_file.name + ".tmp")
            tmp.write_text(json.dumps(msg, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.layout_file)
        return {**ack, "ok": True}

    def _reader(self, conn: socket.socket) -> None:
        buf = b""
        while True:
            try:
                data = conn.recv(4096)
            except OSError:
                return
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                reply = self._on_host_line(line)
                if reply is not None:
                    self._send_to(conn, reply)

    def _on_host_line(self, line: bytes) -> dict | None:
        """Handle one host->deck line; returns a reply to send back (layout_ack) or None."""
        text = line.decode("utf-8", "replace").strip()
        if not text:
            return None
        try:
            msg = json.loads(text)
        except json.JSONDecodeError:
            self._say(f"<- (bad json) {text[:100]}")
            return None
        if not isinstance(msg, dict):
            return None
        kind = msg.get("type")
        reply = None
        if kind == "tile":
            self.tiles[str(msg.get("id"))] = str(msg.get("text"))
            self._say(f"<- tile  {msg.get('id'):<12} {msg.get('text')}")
        elif kind == "state":
            self.states[str(msg.get("id"))] = bool(msg.get("active"))
            self._say(f"<- state {msg.get('id'):<12} {'ON' if msg.get('active') else 'off'}")
        elif kind == "settings":
            for k in ("notify_sound", "click_sound"):
                if isinstance(msg.get(k), str):
                    self.sound_settings[k] = msg[k]
            if isinstance(msg.get("haptics"), bool):
                self.haptics = msg["haptics"]
            if msg.get("language") in ("en", "nl"):  # the Android deck ignores others too
                self.language = msg["language"]
            v = msg.get("volume")
            if isinstance(v, int) and not isinstance(v, bool):
                self.volume = max(0, min(100, v))
                reply = {"type": "volume", "level": self.volume}  # the deck reports it back
            self._say(f"<- settings {self.sound_settings} language={self.language}"
                      f" volume={self.volume}")
        elif kind == "play_sound":
            self.played.append(str(msg.get("sound")))
            self._say(f"<- play_sound {msg.get('sound')}")
        elif kind == "layout" and self.layouts_enabled:
            reply = self._on_layout(msg)
            self._say(f"<- layout {msg.get('id')} rev {msg.get('rev')} -> "
                      f"{'ok' if reply['ok'] else 'refused: ' + reply['error']}")
        else:
            self._say(f"<- (ignored) {text[:100]}")
        with self.recv_cv:
            self.received.append(msg)
            self.recv_cv.notify_all()
        return reply

    def wait_received(self, n: int, timeout: float = 5.0) -> bool:
        """Wait until at least ``n`` host->deck messages have arrived in total."""
        with self.recv_cv:
            return self.recv_cv.wait_for(lambda: len(self.received) >= n, timeout)

    def show(self) -> None:
        for k, v in sorted(self.tiles.items()):
            self._say(f"tile  {k:<12} {v}")
        for k, v in sorted(self.states.items()):
            self._say(f"state {k:<12} {'ON' if v else 'off'}")
        if not self.tiles and not self.states:
            self._say("nothing received yet")

    def n_clients(self) -> int:
        with self.lock:
            return len(self.clients)

    def wait_client(self, timeout: float | None = None) -> bool:
        return self.client_event.wait(timeout)

    def drop(self) -> None:
        with self.lock:
            for c in self.clients:
                try:
                    c.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                c.close()
            n = len(self.clients)
            self.clients.clear()
            self.client_event.clear()
        if n:
            self._say(f"dropped {n} client(s)")

    def send_line(self, line: str) -> int:
        data = (line.rstrip("\n") + "\n").encode()
        with self.lock:
            alive = []
            for c in self.clients:
                try:
                    c.sendall(data)
                    alive.append(c)
                except OSError:
                    c.close()
            self.clients[:] = alive
            if not alive:
                self.client_event.clear()
            return len(alive)

    def send_event(self, button: str, event: str = "press") -> int:
        msg = {"button": button, "event": event, "ts": int(time.time() * 1000)}
        self.sent.append(msg)
        n = self.send_line(json.dumps(msg, separators=(",", ":")))
        self._say(f"{button} {event} -> {n} client(s)")
        return n

    def tap(self, button: str, hold: float = TAP_MS / 1000) -> None:
        self.send_event(button, "press")
        time.sleep(hold)
        self.send_event(button, "release")

    # -- command language ---------------------------------------------------
    def run_command(self, line: str) -> bool:
        """Execute one command. Returns False on 'quit'."""
        line = line.strip()
        if not line or line.startswith("#"):
            return True
        word, _, rest = line.partition(" ")
        rest = rest.strip()
        if word in ("quit", "exit"):
            return False
        if word == "sleep":
            time.sleep(float(rest or 1))
        elif word == "raw":
            self._say(f"raw -> {self.send_line(rest)} client(s)")
        elif word == "drop":
            self.drop()
        elif word == "wait":
            self._say("waiting for a client...")
            self.wait_client()
        elif word == "show":
            self.show()
        elif word == "clients":
            self._say(f"{self.n_clients()} client(s)")
        elif word in ("help", "?"):
            print(__doc__, file=sys.stderr)
        else:
            args = rest.split()
            if not args:
                self.tap(word)
            elif args[0] in ("press", "release"):
                self.send_event(word, args[0])
            elif args[0] == "hold":
                self.tap(word, float(args[1]) if len(args) > 1 else 1.0)
            else:
                self._say(f"unknown command: {line!r} (try 'help')")
        return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Mock deck event server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=7070)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--script", help="file with one command per line")
    g.add_argument("--sequence", help="comma-separated button ids to tap, e.g. b0,b1,b5")
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between taps (--sequence)")
    ap.add_argument("--repeat", type=int, default=1, help="repeat count for --sequence/--script (0 = forever)")
    ap.add_argument("--no-wait", action="store_true", help="don't wait for a client before scripted output")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--hello", action="store_true",
                    help="act as a layout-capable deck: send hello, accept layout pushes")
    ap.add_argument("--layout-file", type=Path,
                    help="persist the accepted layout here (with --hello)")
    args = ap.parse_args(argv)
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

    try:
        dev = MockDevice(args.host, args.port, quiet=args.quiet, hello=args.hello,
                         layout_file=args.layout_file).start()
    except OSError as e:
        print(f"[mock] cannot listen on {args.host}:{args.port}: {e}", file=sys.stderr)
        return 1

    try:
        if args.script or args.sequence:
            if args.script:
                with open(args.script, encoding="utf-8") as f:
                    cmds = f.read().splitlines()
            else:
                cmds = []
                for b in args.sequence.split(","):
                    cmds += [b.strip(), f"sleep {args.interval}"]
            i = 0
            while args.repeat == 0 or i < args.repeat:
                if not args.no_wait and not dev.n_clients():
                    dev.run_command("wait")
                for c in cmds:
                    if not dev.run_command(c):
                        return 0
                i += 1
            time.sleep(0.3)  # let the last lines flush before closing
        else:
            dev._say("interactive; type 'help' for commands")
            for line in sys.stdin:
                try:
                    if not dev.run_command(line):
                        break
                except ValueError as e:
                    dev._say(f"bad argument: {e}")
    except KeyboardInterrupt:
        pass
    finally:
        dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
