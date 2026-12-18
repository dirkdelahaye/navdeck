"""The Home Assistant token at rest, encrypted for the Windows user (DPAPI, J26).

The token file holds either the plain token (what NavDeck wrote before; still read, so an
old file keeps working) or one line ``dpapi:v1:<base64>``: the token encrypted with
``CryptProtectData`` for the signed-in Windows user. Only that user, on this PC, can decrypt
it; a copied file or a backup is useless elsewhere.

- :func:`decode` turns the file's text into the token (plain text passes through).
- :func:`encode` makes the file's text: encrypted on Windows, plain elsewhere (WSL, CI on
  Linux, where the bridge's own POSIX permission check still applies).

Stdlib only (``ctypes``), like the rest of ``bridge.py``'s imports.
"""
from __future__ import annotations

import base64
import os

PREFIX = "dpapi:v1:"
# what goes with the data: a wrong or missing entropy fails the decryption, so another
# program's DPAPI blob can't be passed off as a token by accident
_ENTROPY = b"NavDeck HA token"


class DpapiError(Exception):
    """Encryption or decryption failed (another user's file, a damaged line)."""


def available() -> bool:
    return os.name == "nt"


def is_encrypted(text: str) -> bool:
    return text.strip().startswith(PREFIX)


def _blob_type():  # noqa: ANN202 - a ctypes Structure class, built lazily (Windows only)
    import ctypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]
    return Blob


def _call(fn_name: str, data: bytes) -> bytes:
    import ctypes
    Blob = _blob_type()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = getattr(crypt32, fn_name)
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob), ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
    fn.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buf = ctypes.create_string_buffer(data, len(data))
    ent = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
    blob_in = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_ent = Blob(len(_ENTROPY), ctypes.cast(ent, ctypes.POINTER(ctypes.c_char)))
    blob_out = Blob()
    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    if not fn(ctypes.byref(blob_in), None, ctypes.byref(blob_ent), None, None,
              CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out)):
        raise DpapiError(f"{fn_name} failed (Windows error {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def protect(token: str) -> str:
    """The token as one ``dpapi:v1:`` line (Windows only)."""
    raw = _call("CryptProtectData", token.encode("utf-8"))
    return PREFIX + base64.b64encode(raw).decode("ascii")


def unprotect(text: str) -> str:
    text = text.strip()
    if not text.startswith(PREFIX):
        raise DpapiError("not a dpapi:v1 line")
    if not available():
        raise DpapiError("the token file is encrypted for a Windows user; this isn't Windows")
    try:
        raw = base64.b64decode(text[len(PREFIX):], validate=True)
    except ValueError:
        raise DpapiError("the encrypted token is damaged") from None
    try:
        return _call("CryptUnprotectData", raw).decode("utf-8")
    except UnicodeDecodeError:
        raise DpapiError("the encrypted token is damaged") from None


def decode(text: str) -> str:
    """The token from a token file's text: decrypted, or the plain token as is."""
    return unprotect(text).strip() if is_encrypted(text) else text.strip()


def encode(token: str) -> str:
    """A token file's text for ``token``: encrypted where DPAPI exists, else plain."""
    token = token.strip()
    return (protect(token) if available() else token) + "\n"
