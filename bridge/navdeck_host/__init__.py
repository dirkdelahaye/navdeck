"""NavDeck API host: the bridge's supervisor with a loopback JSON API for the Windows app.

The WinUI app (``apps/windows/``) starts ``python -m navdeck_host``; the host runs ``bridge.py``
as its child (``supervisor``: a Job object, back-off restarts)
and serves ``http://127.0.0.1:<port>/v1/...`` for everything the app shows or does. Every
rule (status colours, notifications, sounds, settings clamping, the layout editor and its
demo deck, deploy) lives here in Python, not re-implemented in C#.

Stdlib only. See ``docs/host-api.md`` for the endpoints and why the API lives here and
not inside ``bridge.py``.
"""

API_VERSION = 1
APP_NAME = "NavDeck"  # folder name under %APPDATA% / %LOCALAPPDATA%
