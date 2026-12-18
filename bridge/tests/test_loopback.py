"""No firewall prompt on first run (docs/user-journey.md J25): everything NavDeck listens on
is loopback only.

Windows Defender Firewall asks "allow access?" the first time a program listens on a
non-loopback address. NavDeck's listeners, and what keeps each one on loopback:

- the host API (navdeck_host.server.ApiServer): binds 127.0.0.1, checked here at runtime;
- the deck link and the camera stream: ``adb forward tcp:<port>|tcp:0 tcp:<device port>``.
  The adb server binds those forwards (and its own port 5037) on localhost unless it's started
  with ``-a`` or ``ADB_SERVER_SOCKET``; the bridge never passes either, checked here;
- the WinUI app: no listener at all (it calls the host API), checked here.

Outgoing connections (Home Assistant, the camera's source) never prompt. Run from bridge/:
python -m unittest tests.test_loopback
"""
from __future__ import annotations

import ast
import re
import socket
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRIDGE = HERE.parent
REPO = BRIDGE.parent
sys.path.insert(0, str(BRIDGE))

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
WIDE = {"0.0.0.0", "::", ""}   # "" = INADDR_ANY in Python's socket API

# Client sockets that bind a LAN adapter's own address on port 0 (an ephemeral port) only to
# pick the adapter a query leaves through, and read nothing but the answers to it. Checked on
# Windows 11 with a never-seen python.exe (no firewall rule for it): no prompt, no rule
# created (2026-12-01). Each entry is reviewed: (file, the variable holding the address).
EPHEMERAL_CLIENTS = {
    ("mdns.py", "addr"),   # J6: Home Assistant discovery, a legacy unicast-response mDNS query
}


def shipped_py() -> list[Path]:
    """The Python that ships (package.ps1 copies bridge/*.py and navdeck_host/*.py)."""
    return sorted(BRIDGE.glob("*.py")) + sorted((BRIDGE / "navdeck_host").glob("*.py"))


def _literal(node: ast.AST) -> object:
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError):
        return None


def _call_name(node: ast.Call) -> str:
    f = node.func
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


class ApiServerBindsLoopback(unittest.TestCase):
    def test_bound_address(self) -> None:
        from navdeck_host.server import ApiServer
        srv = ApiServer(host=None, token="t" * 32)   # type: ignore[arg-type]  (never served)
        try:
            self.assertEqual(srv.server_address[0], "127.0.0.1")
            self.assertEqual(srv.socket.family, socket.AF_INET)
            self.assertTrue(srv.url.startswith("http://127.0.0.1:"))
        finally:
            srv.server_close()


class NoWideBinds(unittest.TestCase):
    """A static sweep, so a new listener can't slip in on 0.0.0.0."""

    def test_no_wildcard_address_literals(self) -> None:
        for path in shipped_py():
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and node.value in ("0.0.0.0", "::"):
                    self.fail(f"{path.name}:{node.lineno}: wildcard address {node.value!r}")

    def test_every_bind_is_loopback(self) -> None:
        """``x.bind((host, port))``, ``*HTTPServer((host, port), …)``, ``create_server`` and
        ``start_server``: a literal host must be loopback; a variable host must default to
        loopback (mock_device's ``host="127.0.0.1"``, a test tool that doesn't ship in use)."""
        calls = {"bind", "create_server", "start_server", "HTTPServer", "ThreadingHTTPServer",
                 "TCPServer", "ThreadingTCPServer", "__init__"}
        seen = 0
        for path in shipped_py():
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and _call_name(node) in calls and node.args):
                    continue
                addr = node.args[0]
                if not isinstance(addr, ast.Tuple) or len(addr.elts) != 2:
                    continue
                seen += 1
                host = addr.elts[0]
                val = _literal(host)
                where = f"{path.name}:{node.lineno}"
                port = _literal(addr.elts[1])
                if isinstance(val, str):
                    self.assertIn(val, LOOPBACK, f"{where}: binds {val!r}")
                elif isinstance(host, ast.Name) and (path.name, host.id) in EPHEMERAL_CLIENTS:
                    self.assertEqual(port, 0, f"{where}: an ephemeral client socket binds port 0")
                elif isinstance(host, ast.Name):
                    self.assertEqual(self._default_of(tree, host.id), "127.0.0.1",
                                     f"{where}: binds {host.id}, which doesn't default to loopback")
                else:
                    self.assertNotIn(val, WIDE, f"{where}: binds a wildcard address")
        self.assertGreaterEqual(seen, 2, "the sweep found no binds: is it still looking?")

    @staticmethod
    def _default_of(tree: ast.AST, name: str) -> object:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = node.args
                pos = a.posonlyargs + a.args
                for arg, d in zip(pos[len(pos) - len(a.defaults):], a.defaults):
                    if arg.arg == name:
                        return _literal(d)
                for arg, d in zip(a.kwonlyargs, a.kw_defaults):
                    if arg.arg == name and d is not None:
                        return _literal(d)
        return None

    def test_adb_never_listens_wide(self) -> None:
        """``adb -a`` (or ADB_SERVER_SOCKET=tcp:…) makes the adb server and every forward listen
        on all interfaces. No shipped code passes either."""
        for path in shipped_py():
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("ADB_SERVER_SOCKET", text, path.name)
            tree = ast.parse(text, str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.List):
                    items = [_literal(e) for e in node.elts]
                    if "-a" in items and any(i in ("forward", "start-server", "nodaemon", "server")
                                             for i in items):
                        self.fail(f"{path.name}:{node.lineno}: adb -a listens on all interfaces")

    def test_adb_forwards_are_tcp_to_tcp(self) -> None:
        """Forwards are ``tcp:<host port>`` (adb binds it on localhost); never a wide spec."""
        bridge = (BRIDGE / "bridge.py").read_text(encoding="utf-8")
        forwards = re.findall(r'"forward",\s*f?"([^"]+)"', bridge)
        self.assertTrue(forwards, "no adb forward found in bridge.py")
        for spec in forwards:
            if spec.startswith("--"):   # --list, --remove
                continue
            self.assertTrue(spec.startswith("tcp:"), spec)
            self.assertNotIn("0.0.0.0", spec)

    def test_windows_app_has_no_listener(self) -> None:
        src = REPO / "apps" / "windows" / "src"
        if not src.is_dir():
            self.skipTest("no apps/windows/src")
        pat = re.compile(r"\b(HttpListener|TcpListener|UdpClient|Kestrel|WebApplication"
                         r"|\.Bind\s*\(|IPAddress\.Any|IPv6Any)\b")
        for path in src.rglob("*.cs"):
            if "obj" in path.parts or "bin" in path.parts:
                continue
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                self.assertIsNone(pat.search(line), f"{path.name}:{i}: {line.strip()}")


if __name__ == "__main__":
    unittest.main()
