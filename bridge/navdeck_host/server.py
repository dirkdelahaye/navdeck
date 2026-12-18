"""The loopback HTTP server: auth, routing, JSON. All logic is in ``core.Host``.

Security (docs/host-api.md):
- binds 127.0.0.1 only;
- every request needs ``Authorization: Bearer <token>`` (compared with ``hmac.compare_digest``);
- a ``Host`` header that isn't ``127.0.0.1:<port>`` / ``localhost:<port>`` is refused (DNS
  rebinding), and so is any request with an ``Origin`` header (a browser page: CSRF);
- request bodies are capped at 2 MB.
"""
from __future__ import annotations

import base64

import hmac
import json
import logging
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from . import API_VERSION
from .core import ApiError, Host, bad

log = logging.getLogger("navdeck.host")

MAX_BODY = 2 * 1024 * 1024

Handler = Callable[[Host, dict[str, Any], dict[str, str], re.Match], Any]
ROUTES: list[tuple[str, re.Pattern, Handler]] = []


def route(method: str, pattern: str) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        ROUTES.append((method, re.compile("^/v1/" + pattern + "$"), fn))
        return fn
    return deco


def _int(q: dict[str, str], key: str, default: int) -> int:
    try:
        return int(q.get(key, default))
    except ValueError:
        raise bad(f"{key}: a number") from None


def _float(q: dict[str, str], key: str, default: float) -> float:
    try:
        return float(q.get(key, default))
    except ValueError:
        raise bad(f"{key}: a number") from None


# -- status and bridge -------------------------------------------------------------------------

@route("GET", "health")
def _health(h, b, q, m):
    return {"ok": True, "version": API_VERSION, "mode": h.mode}


@route("GET", "status")
def _status(h, b, q, m):
    return h.status()


@route("GET", "events")
def _events(h, b, q, m):
    items, last = h.events.after(_int(q, "after", 0), _float(q, "wait", 0))
    return {"events": items, "last": last}


@route("POST", "bridge/restart")
def _restart(h, b, q, m):
    return h.restart_bridge()


@route("POST", "shutdown")
def _shutdown(h, b, q, m):
    threading.Thread(target=h.request_shutdown, daemon=True).start() \
        if hasattr(h, "request_shutdown") else None
    return {"ok": True}


# -- settings, sounds, deck ------------------------------------------------------------------

@route("GET", "settings")
def _get_settings(h, b, q, m):
    return h.get_settings()


@route("PUT", "settings")
def _put_settings(h, b, q, m):
    return h.put_settings(b)


@route("GET", "sounds")
def _sounds(h, b, q, m):
    return h.sounds()


@route("POST", "deck/sound")
def _deck_sound(h, b, q, m):
    return h.play_sound(b)


@route("POST", "deck/volume")
def _deck_volume(h, b, q, m):
    return h.set_volume(b)


@route("POST", "deck/brightness")
def _deck_bright(h, b, q, m):
    return h.set_brightness(b)


@route("POST", "deck/off")
def _deck_off(h, b, q, m):
    return h.deck_off(b)


@route("GET", "cameras")
def _cameras(h, b, q, m):
    return {"cameras": h.cameras()}


@route("POST", "deck/camera")
def _deck_camera(h, b, q, m):
    return h.test_camera(b)


@route("POST", "deck/wake")
def _deck_wake(h, b, q, m):
    return h.wake()


# -- config, files, decks ----------------------------------------------------------------------

@route("GET", "config/(homeassistant|voice|state|bridge)")
def _get_config(h, b, q, m):
    return h.get_config(m.group(1))


@route("PUT", "config/(homeassistant|voice|state|bridge)")
def _put_config(h, b, q, m):
    return h.put_config(m.group(1), b)


@route("POST", "config/homeassistant/test")
def _ha_test(h, b, q, m):
    return h.ha_test(b)


@route("GET", "paths")
def _paths(h, b, q, m):
    return h.get_paths()


@route("GET", "logs")
def _logs(h, b, q, m):
    return h.logs(q.get("name", "bridge"), _int(q, "lines", 200), q.get("level", ""),
                  q.get("q", ""))


@route("GET", "decks")
def _decks(h, b, q, m):
    return {"decks": h.decks()}


@route("POST", r"decks/([A-Za-z0-9_-]+)/enabled")
def _deck_enabled(h, b, q, m):
    return h.set_deck_enabled(m.group(1), b)


@route("DELETE", r"decks/([A-Za-z0-9_-]+)")
def _deck_delete(h, b, q, m):
    force = q.get("force") in ("1", "true") or b.get("force") is True
    return h.delete_deck(m.group(1), {"force": force})


@route("POST", "decks")
def _deck_add(h, b, q, m):
    return h.add_deck(b)


@route("GET", r"decks/([A-Za-z0-9_-]+)/setup")
def _deck_setup(h, b, q, m):
    return h.deck_setup(m.group(1))


@route("POST", r"decks/([A-Za-z0-9_-]+)/setup")
def _deck_set_setup(h, b, q, m):
    return h.set_deck_setup(m.group(1), b)


# -- onboarding: Home Assistant on the LAN, Android connection tools, devices ---------------

@route("GET", "ha/discover")
def _ha_discover(h, b, q, m):
    return h.ha_discover(_float(q, "timeout", 2.0))


@route("GET", "adb/tools")
def _adb_tools(h, b, q, m):
    return h.adb_tools()


@route("POST", "adb/install-tools")
def _adb_install_tools(h, b, q, m):
    return h.install_adb_tools(b)


@route("GET", "adb/devices")
def _adb_devices(h, b, q, m):
    return h.adb_devices()


@route("GET", "adb/diagnose")
def _adb_diagnose(h, b, q, m):
    return h.adb_diagnose()


@route("GET", "icons")
def _icons(h, b, q, m):
    return {"icons": h.icons()}


@route("GET", r"icons/([A-Za-z0-9_-]+)\.png")
def _icon(h, b, q, m):
    return ("image/png", h.icon_png(m.group(1)))


# -- layouts and deploy ------------------------------------------------------------------------

@route("GET", "layouts")
def _layouts(h, b, q, m):
    return {"layouts": h.layouts()}


@route("GET", r"layouts/([A-Za-z0-9_-]+)")
def _layout(h, b, q, m):
    return h.layout(m.group(1))


@route("POST", "layouts/edit")
def _layout_edit(h, b, q, m):
    return h.layout_edit(b)


@route("POST", "layouts/item")
def _layout_item(h, b, q, m):
    return h.item_form(b)


@route("POST", "layouts/check")
def _layout_check(h, b, q, m):
    return h.layout_check(b)


@route("POST", "layouts/save")
def _layout_save(h, b, q, m):
    return h.layout_save(b)


@route("POST", "layouts/new")
def _layout_new(h, b, q, m):
    return h.layout_new(b)


@route("POST", "layouts/starter")
def _layout_starter(h, b, q, m):
    return h.layout_starter(b)


@route("POST", "layouts/text")
def _layout_text(h, b, q, m):
    return h.layout_text(b)


@route("POST", "layouts/key")
def _layout_key(h, b, q, m):
    res = h.layout_key(b)
    for t in res["types"]:  # the tiny previews (no Pillow: none, the names still say it)
        spec, view = t.pop("item_spec"), t.pop("view")
        try:
            t["preview"] = base64.b64encode(_renderer(h).key_png(spec, view=view)).decode()
        except ApiError:
            t["preview"] = None
    return res


@route("GET", "ha/deck_entities")
def _ha_deck_entities(h, b, q, m):
    return h.deck_entities(q.get("all") in ("1", "true"), q.get("type") or None,
                           q.get("domain") or None)


@route("GET", "ha/cameras")
def _ha_cameras(h, b, q, m):
    return h.ha_cameras()


@route("POST", "layouts/cameras")
def _layout_cameras(h, b, q, m):
    return h.layout_cameras(b)


@route("POST", "camera/test")
def _camera_test(h, b, q, m):
    return h.camera_test(b)


@route("GET", "camera/libs")
def _camera_libs(h, b, q, m):
    return h.camera_libs()


@route("POST", "camera/libs")
def _camera_libs_download(h, b, q, m):
    return h.camera_libs_download(b)


@route("GET", "ha/areas")
def _ha_areas(h, b, q, m):
    return {"areas": h.ha_areas()}


@route("POST", "deploy")
def _deploy(h, b, q, m):
    return h.deploy(b)


@route("POST", "deck/install")
def _deck_install(h, b, q, m):
    return h.install(b)


@route("POST", "deck/update/retry")
def _deck_update_retry(h, b, q, m):
    return h.update_retry(b)


@route("GET", "history")
def _history(h, b, q, m):
    return {"history": h.history()}


@route("GET", "jobs/([0-9a-f]+)")
def _job(h, b, q, m):
    return h.job(m.group(1))


# -- demo --------------------------------------------------------------------------------------

@route("POST", "demo/load")
def _demo_load(h, b, q, m):
    return h.demo_load(b)


@route("GET", "demo")
def _demo(h, b, q, m):
    return h._need_demo().state()


@route("POST", "demo/press")
def _demo_press(h, b, q, m):
    btn = b.get("button")
    if not isinstance(btn, str):
        raise bad("button: an id")
    ev = str(b.get("event", "press"))
    if ev not in ("press", "release", "hold"):
        raise bad("event: press, release or hold")
    return h._need_demo().press(btn, ev, b.get("confirmed") is True)


@route("POST", "demo/dimmer")
def _demo_dimmer(h, b, q, m):
    btn, level, on = b.get("button"), b.get("level"), b.get("on")
    if not isinstance(btn, str):
        raise bad("button: an id")
    if level is not None and (isinstance(level, bool) or not isinstance(level, int)):
        raise bad("level: 0..100")
    if on is not None and not isinstance(on, bool):
        raise bad("on: true or false")
    kelvin, rgb = b.get("kelvin"), b.get("rgb")
    if kelvin is not None and (isinstance(kelvin, bool) or not isinstance(kelvin, int)):
        raise bad("kelvin: a colour temperature, e.g. 2700")
    if rgb is not None and not (isinstance(rgb, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", rgb)):
        raise bad('rgb: a colour like "#ff3b30"')
    return h._need_demo().dimmer(btn, level=level, on=on, kelvin=kelvin, rgb=rgb)


@route("POST", "demo/climate")
def _demo_climate(h, b, q, m):
    import climate as CL
    btn = b.get("button")
    if not isinstance(btn, str):
        raise bad("button: an id")
    if "target" in b:
        t = b["target"]
        if isinstance(t, bool) or not isinstance(t, (int, float)):
            raise bad("target: a temperature")
        return h._need_demo().climate(btn, "target", float(t))
    for kind in CL.KINDS:
        if kind in b:
            if not isinstance(b[kind], str) or not b[kind]:
                raise bad(f"{kind}: a mode name")
            return h._need_demo().climate(btn, kind, b[kind])
    raise bad("one of target, hvac_mode, preset_mode, fan_mode")


@route("POST", "demo/live")
def _demo_live(h, b, q, m):
    on = bool(b.get("on"))
    if on and b.get("confirm") is not True:
        raise ApiError(428, "confirm", "Live mode really calls Home Assistant: "
                                       "send confirm: true after asking the person.")
    return h._need_demo().set_live(on)


@route("POST", "demo/note")
def _demo_note(h, b, q, m):
    text = b.get("text")
    if not isinstance(text, str) or not text or len(text) > 300:
        raise bad("text: one line")
    return h._need_demo().note(text)


@route("POST", "demo/reset")
def _demo_reset(h, b, q, m):
    return h._need_demo().reset()


@route("POST", "demo/poll")
def _demo_poll(h, b, q, m):
    return h._need_demo().poll()


# -- Home Assistant pickers and render -----------------------------------------------------

@route("GET", "ha/entities")
def _ha_entities(h, b, q, m):
    return {"entities": h.ha_entities(q.get("q", ""), _int(q, "limit", 50))}


@route("GET", "ha/services")
def _ha_services(h, b, q, m):
    return {"services": h.ha_services(q.get("q", ""), _int(q, "limit", 50))}


# -- the deck as a picture (deckrender.py) ------------------------------------------------

def _renderer(h):
    r = getattr(h, "_renderer", None)
    if r is None:
        from .render import Renderer
        r = h._renderer = Renderer(h)
    return r


@route("GET", "render")
def _render_mirror(h, b, q, m):
    return ("image/png", _renderer(h).mirror(q.get("deck", ""), _float(q, "zoom", 2.0)))


@route("POST", "render")
def _render_spec(h, b, q, m):
    spec = b.get("spec")
    if not isinstance(spec, dict):
        raise bad("spec: a layout spec (layouts/check gives one)")
    caps = b.get("caps")
    if caps is None and isinstance(b.get("deck"), str):
        import layout_editor as E
        try:
            caps = E.deck_caps(h.load_host(), b["deck"])
        except ApiError:
            caps = None
    banner = b.get("banner")
    return ("image/png", _renderer(h).draw(
        spec, view=b.get("view") if isinstance(b.get("view"), dict) else None,
        light=str(b.get("light", "green")), volume=b.get("volume"),
        brightness=b.get("brightness"), lang=str(b.get("lang", "en")),
        caps=caps if isinstance(caps, dict) else None, zoom=float(b.get("zoom", 2.0)),
        open_picker=b.get("open_picker"), pressed=b.get("pressed"),
        open_thermo=b.get("open_thermo") if isinstance(b.get("open_thermo"), str) else None,
        hold_progress=b.get("hold_progress"), confirm=b.get("confirm"),
        confirm_pressed=b.get("confirm_pressed"),
        banner=(str(banner[0]), int(banner[1])) if isinstance(banner, list) and len(banner) == 2
        else None))


# --------------------------------------------------------------------------------------------

class ApiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, host: Host, token: str, port: int = 0) -> None:
        if not token or len(token) < 16:
            raise ValueError("the API token must be at least 16 characters")
        self.host_obj = host
        self.token = token
        super().__init__(("127.0.0.1", port), RequestHandler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class RequestHandler(BaseHTTPRequestHandler):
    server: ApiServer
    protocol_version = "HTTP/1.1"
    server_version = "NavDeckHost"
    sys_version = ""

    def log_message(self, fmt: str, *args: Any) -> None:  # never log tokens or bodies
        log.debug("api %s", fmt % args)

    def _send(self, status: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status: int, code: str, message: str) -> None:
        self._send(status, json.dumps({"error": {"code": code, "message": message}},
                                      ensure_ascii=False).encode("utf-8"))

    def _drain(self, n: int, limit: int = 4 * MAX_BODY, seconds: float = 0.5) -> None:
        """Read and drop what the client is sending (bounded in bytes and time)."""
        import time
        end = time.monotonic() + seconds
        left = min(n, limit)
        try:
            self.connection.settimeout(0.05)
            while left > 0 and time.monotonic() < end:
                try:
                    chunk = self.rfile.read1(min(65536, left))
                except TimeoutError:
                    continue
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    def _allowed(self) -> bool:
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").lower()
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self._error(403, "bad_host", "loopback only")
            return False
        if self.headers.get("Origin") is not None:
            self._error(403, "origin", "browser requests are not allowed")
            return False
        auth = self.headers.get("Authorization") or ""
        given = auth[7:] if auth.startswith("Bearer ") else ""
        if not hmac.compare_digest(given.encode("utf-8"), self.server.token.encode("utf-8")):
            self._error(401, "unauthorized", "missing or wrong token")
            return False
        return True

    def _handle(self) -> None:
        if not self._allowed():
            return
        parsed = urllib.parse.urlsplit(self.path)
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        body: Any = {}
        length = self.headers.get("Content-Length")
        if length:
            try:
                n = int(length)
            except ValueError:
                return self._error(400, "bad_request", "bad Content-Length")
            if n > MAX_BODY:
                self.close_connection = True
                self._drain(n)  # unread bytes would make Windows reset before the client reads
                return self._error(413, "too_large", "request body over 2 MB")
            data = self.rfile.read(n)
            if data:
                try:
                    body = json.loads(data.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    return self._error(400, "bad_json", "the body is not JSON")
        elif self.command in ("POST", "PUT") and self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return self._error(411, "length_required", "send Content-Length")
        method = "GET" if self.command == "HEAD" else self.command
        path_ok = False
        for meth, pat, fn in ROUTES:
            m = pat.match(parsed.path)
            if not m:
                continue
            path_ok = True
            if meth != method:
                continue
            if method in ("POST", "PUT") and not isinstance(body, dict):
                return self._error(400, "bad_json", "the body must be a JSON object")
            try:
                out = fn(self.server.host_obj, body if isinstance(body, dict) else {}, query, m)
            except ApiError as e:
                return self._error(e.status, e.code, e.message)
            except Exception:  # noqa: BLE001
                log.exception("api %s %s failed", method, parsed.path)
                return self._error(500, "internal", "internal error (see host.log)")
            if isinstance(out, tuple):
                return self._send(200, out[1], out[0])
            return self._send(200, json.dumps(out, ensure_ascii=False, default=str)
                              .encode("utf-8"))
        if path_ok:
            return self._error(405, "method", "method not allowed")
        return self._error(404, "not_found", "no such endpoint")

    do_GET = do_POST = do_PUT = do_HEAD = _handle

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle()
