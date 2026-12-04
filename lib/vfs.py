"""Kodi VFS and URL-safe path helpers (xbmcvfs has no isdir/isfile)."""

from __future__ import annotations

import re
import stat

import xbmcvfs

_URL_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)(.*)$")
_WIN_DRIVE_RE = re.compile(r"^[a-zA-Z]:(?:/|$)")
_SMB_LIKE_SCHEMES = frozenset({"smb://", "cifs://"})


def vfs_path(path: str) -> str:
    """Normalize path separators to forward slashes without mangling URL schemes."""
    if not path:
        return ""
    match = _URL_SCHEME_RE.match(path)
    if match:
        scheme, rest = match.groups()
        return scheme + rest.replace("\\", "/")
    if path.startswith("\\\\"):
        return "//" + path[2:].replace("\\", "/")
    return path.replace("\\", "/")


def _root_prefix(norm: str) -> str:
    """Return the non-trimmable root prefix of a normalized path, if any."""
    match = _URL_SCHEME_RE.match(norm)
    if match:
        scheme, rest = match.groups()
        parts = [p for p in rest.split("/") if p]
        if not parts:
            return scheme.rstrip("/")
        if scheme.lower() in _SMB_LIKE_SCHEMES and len(parts) >= 2:
            return f"{scheme}{parts[0]}/{parts[1]}"
        return f"{scheme}{parts[0]}"
    if norm.startswith("//"):
        parts = [p for p in norm[2:].split("/") if p]
        if len(parts) >= 2:
            return f"//{parts[0]}/{parts[1]}"
        if len(parts) == 1:
            return f"//{parts[0]}"
        return "//"
    if _WIN_DRIVE_RE.match(norm):
        return f"{norm[:2]}/"
    if norm.startswith("/"):
        return "/"
    return ""


def vfs_rstrip(path: str) -> str:
    """Strip trailing slashes unless the path is already a filesystem/share root."""
    norm = vfs_path(path)
    if not norm:
        return ""
    root = _root_prefix(norm)
    stripped = norm.rstrip("/")
    if root and len(stripped) < len(root.rstrip("/")):
        return root
    if root in ("/",) and not stripped:
        return "/"
    if _WIN_DRIVE_RE.match(norm) and len(stripped) == 2:
        return f"{stripped}/"
    return stripped


def vfs_join(base: str, *parts: str) -> str:
    """Join a Kodi VFS or OS path with child segments using forward slashes."""
    result = vfs_rstrip(base)
    for part in parts:
        clean = vfs_path(part).strip("/")
        if not clean:
            continue
        if not result:
            result = clean
        elif result.endswith("/"):
            result = f"{result}{clean}"
        else:
            result = f"{result}/{clean}"
    return result


def vfs_basename(path: str) -> str:
    """Return the final path component after stripping trailing slashes."""
    trimmed = vfs_rstrip(path)
    if not trimmed:
        return ""
    root = _root_prefix(trimmed)
    if root and trimmed.rstrip("/") == root.rstrip("/"):
        return ""
    idx = trimmed.rfind("/")
    return trimmed[idx + 1 :] if idx >= 0 else trimmed


def vfs_dirname(path: str) -> str:
    """Return the parent directory, or '' when already at a filesystem/VFS share root."""
    trimmed = vfs_rstrip(path)
    if not trimmed:
        return ""
    root = _root_prefix(trimmed)
    if root and trimmed.rstrip("/") == root.rstrip("/"):
        return ""
    idx = trimmed.rfind("/")
    if idx < 0:
        return ""
    parent = trimmed[:idx]
    if not parent and root == "/":
        return "/"
    if _WIN_DRIVE_RE.match(trimmed) and len(parent) == 2:
        return f"{parent}/"
    if root and len(parent) < len(root.rstrip("/")):
        return ""
    return parent


def vfs_splitext(path: str) -> tuple[str, str]:
    """Split file extension on the basename only (ignores dots in parent directories)."""
    trimmed = vfs_rstrip(path)
    base = vfs_basename(trimmed)
    dot = base.rfind(".")
    if dot <= 0:
        return trimmed, ""
    ext = base[dot:]
    stem = trimmed[: len(trimmed) - len(ext)]
    return stem, ext


def _entry_name(entry) -> str:
    if isinstance(entry, (list, tuple)):
        return ""
    if isinstance(entry, bytes):
        entry = entry.decode("utf-8", errors="replace")
    return str(entry).rstrip("/\\")


def vfs_listdir(path: str) -> list[tuple[str, bool]]:
    """List directory entries as (name, is_dir) pairs.

    Kodi returns (dirs, files) tuples from xbmcvfs.listdir, not a flat list.
    """
    try:
        raw = xbmcvfs.listdir(path)
    except (OSError, RuntimeError, ValueError):
        return []
    if not raw:
        return []

    entries: list[tuple[str, bool]] = []
    if isinstance(raw, tuple) and len(raw) == 2:
        dirs, files = raw
        for name in dirs or []:
            clean = _entry_name(name)
            if clean and clean not in (".", ".."):
                entries.append((clean, True))
        for name in files or []:
            clean = _entry_name(name)
            if clean and clean not in (".", ".."):
                entries.append((clean, False))
        return entries

    iterable = raw if isinstance(raw, (list, tuple)) else [raw]
    for entry in iterable:
        clean = _entry_name(entry)
        if not clean or clean in (".", ".."):
            continue
        full = vfs_join(path, clean)
        entries.append((clean, vfs_isdir(full)))
    return entries


def vfs_isdir(path: str) -> bool:
    if not path:
        return False
    if not xbmcvfs.exists(path):
        return False
    try:
        st = xbmcvfs.Stat(path)
        mode = st.st_mode()
        if callable(mode):
            mode = mode()
        return bool(stat.S_ISDIR(mode))
    except (OSError, RuntimeError, ValueError, AttributeError, TypeError):
        return False
