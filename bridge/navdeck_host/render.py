"""The deck screen as a PNG, drawn by ``deckrender.py`` (the one PC-side port of the deck's
``DeckView``), so the app's live mirror, the editor grid and the demo deck look exactly like
the device. The app keeps only the geometry in C# (for clicks), checked against this module's
numbers by ``apps/windows/tools/deck_geometry.py`` and its tests.

``mirror``: a deck's current layout with what the bridge is telling it to show (status.json
``view``; a bridge from before that key existed gives "--" values, like a deck that just
connected). ``draw``: any spec + state (editor and demo).
"""
from __future__ import annotations

import hashlib
import io
import json
import threading
from typing import Any, Mapping

import i18n  # bridge/i18n.py
import layout_editor as E
import layouts as L

from .core import ApiError, Host

MAX_ZOOM = 4.0
_CACHE_MAX = 16


class Renderer:
    def __init__(self, host: Host) -> None:
        self.host = host
        self._cache: dict[str, bytes] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _r() -> Any:
        try:
            import deckrender as R
        except ImportError:
            raise ApiError(501, "no_pillow",
                           "Drawing the deck needs Pillow (pip install pillow).") from None
        return R

    def draw(self, spec: Mapping[str, Any], *, view: Mapping[str, Any] | None = None,
             light: str = "green", volume: int | None = None, brightness: int | None = None,
             lang: str = "en", caps: Mapping[str, Any] | None = None, zoom: float = 2.0,
             open_picker: str | None = None, pressed: str | None = None,
             banner: tuple[str, int] | None = None, open_thermo: str | None = None,
             hold_progress: Any = None,
             confirm: Any = None, confirm_pressed: Any = None) -> bytes:
        """``hold_progress`` 0..1: the pressed key's hold bar. ``confirm``: the id of the key
        whose confirm overlay is open (``confirm_pressed``: "ok" / "cancel" under the finger)."""
        R = self._r()
        zoom = max(0.5, min(MAX_ZOOM, float(zoom)))
        hold = (max(0.0, min(1.0, float(hold_progress)))
                if isinstance(hold_progress, (int, float)) and not isinstance(hold_progress, bool)
                else 0.0)
        conf = (confirm, False) if isinstance(confirm, str) and confirm else None
        cpress = confirm_pressed if confirm_pressed in ("ok", "cancel") else None
        key = hashlib.sha1(json.dumps([spec, view, light, volume, brightness, lang, caps, zoom,
                                       open_picker, pressed, banner, open_thermo, hold, conf,
                                       cpress],
                                      sort_keys=True,
                                      default=str).encode()).hexdigest()
        with self._lock:
            hit = self._cache.get(key)
        if hit is not None:
            return hit
        st = R.DeckState(view=view_tuples(view or {}), light=light, open_picker=open_picker,
                         pressed=pressed, banner=banner, lang=lang, open_thermo=open_thermo,
                         hold_progress=hold, confirm=conf, confirm_pressed=cpress)
        if isinstance(volume, int):
            st.volume = max(0, min(100, volume))
        if isinstance(brightness, int):
            st.brightness = max(R.MIN_BRIGHT, min(100, brightness))
        img = R.render(spec, st, caps, zoom=zoom, supersample=2)
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=False)
        data = buf.getvalue()
        with self._lock:
            if len(self._cache) >= _CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = data
        return data

    def key_png(self, spec: Mapping[str, Any], *, view: Mapping[str, Any] | None = None,
                px: int = 96) -> bytes:
        """One key of a one-key spec (row 0, col 0), about ``px`` square: the simple
        editor's tiny preview of a key type (J12)."""
        R = self._r()
        geo = R.geometry(spec, None)
        zoom = max(0.2, min(MAX_ZOOM, px / geo.key_px))
        st = R.DeckState(view=view_tuples(view or {}), lang=str(spec.get("lang", "en")))
        img = R.render(spec, st, None, zoom=zoom, supersample=2)
        left, top, right, bottom = geo.key_box(0, 0)
        img = img.crop((round(left * zoom), round(top * zoom), round(right * zoom),
                        round(bottom * zoom)))
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=False)
        return buf.getvalue()

    def mirror(self, name: str = "", zoom: float = 2.0) -> bytes:
        """The deck ``name`` (or the first one) as it looks now."""
        st = self.host.read_status() or {}
        devices = st.get("devices") if isinstance(st.get("devices"), dict) else {}
        if not name and devices:
            name = next(iter(devices))
        d = devices.get(name) if devices else st
        if not isinstance(d, dict):
            raise ApiError(404, "not_found", f"no deck {name!r}")
        host = self.host.load_host()
        lid = d.get("layout") or d.get("active_layout")
        if not lid and name in host.devices:
            lid = host.devices[name].layout
        path = L.library(host.layouts_dir).get(lid or "")
        if path is None:
            raise ApiError(404, "no_layout", f"deck {name!r} has no layout in the library")
        try:
            lay = L.load_layout(path, icons=set(self.host.icons()))
        except L.LayoutError as e:
            raise ApiError(422, "bad_layout", str(e)) from None
        lang = d.get("language") or i18n.effective(self.host.settings.language)
        view = d.get("view") if isinstance(d.get("view"), dict) else st.get("view")
        link = bool(d.get("link", st.get("link")))
        ha = d.get("ha", st.get("ha"))
        light = ("green" if ha == "ok" else "amber") if link else "red"
        vol = d.get("volume") if isinstance(d.get("volume"), dict) else None
        scr = d.get("screen") if isinstance(d.get("screen"), dict) else None
        return self.draw(L.spec(lay, lang), view=view if isinstance(view, dict) else None,
                         light=light, volume=(vol or {}).get("level"),
                         brightness=(scr or {}).get("bright"), lang=lang,
                         caps=E.deck_caps(host, name), zoom=zoom)


def view_tuples(view: Mapping[str, Any]) -> dict[tuple[str, str], Any]:
    """status.json / API ``view`` JSON back to deckrender's ``{(kind, id): value}``."""
    out: dict[tuple[str, str], Any] = {}
    for group, kind in (("tiles", "tile"), ("states", "state"), ("levels", "level"),
                        ("weather", "weather"), ("climates", "climate")):
        g = view.get(group)
        if isinstance(g, dict):
            for iid, v in g.items():
                out[(kind, str(iid))] = v
    return out
