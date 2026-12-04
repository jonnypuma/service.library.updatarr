"""Cooldown cache for unfixable library items so scheduled runs skip repeated dead-end scrapes."""

from __future__ import annotations

import json
import time

import xbmc
import xbmcaddon
import xbmcvfs

from lib.jsonrpc import log
from lib.models import LibraryItem
from lib.settings import ADDON_ID

COOLDOWN_VERSION = 1
COOLDOWN_FILENAME = "unfixable_cache.json"
_MAX_RETENTION_SEC = 90 * 86400


def _cooldown_path() -> str:
    profile = xbmcaddon.Addon(id=ADDON_ID).getAddonInfo("profile")
    return xbmcvfs.translatePath(f"{profile}{COOLDOWN_FILENAME}")


def _item_key(item: LibraryItem) -> str:
    return f"{item.item_type}:{item.item_id}"


def load_cooldown_map() -> dict[str, int]:
    path = _cooldown_path()
    if not xbmcvfs.exists(path):
        return {}
    try:
        handle = xbmcvfs.File(path)
        raw = handle.read()
        handle.close()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        payload = json.loads(raw)
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        log(f"Failed to read cooldown cache: {exc}", xbmc.LOGWARNING)
        return {}

    if not isinstance(payload, dict) or int(payload.get("version") or 0) != COOLDOWN_VERSION:
        return {}

    entries_raw = payload.get("entries")
    if not isinstance(entries_raw, dict):
        return {}

    entries: dict[str, int] = {}
    for key, val in entries_raw.items():
        try:
            epoch = int(val)
            if epoch > 0:
                entries[str(key)] = epoch
        except (TypeError, ValueError):
            continue
    return entries


def save_cooldown_map(entries: dict[str, int]) -> None:
    now = int(time.time())
    pruned = {k: v for k, v in entries.items() if (now - v) < _MAX_RETENTION_SEC}
    path = _cooldown_path()
    tmp_path = f"{path}.tmp"
    serialized = json.dumps({"version": COOLDOWN_VERSION, "entries": pruned}, indent=2)
    try:
        handle = xbmcvfs.File(tmp_path, "w")
        handle.write(serialized)
        handle.close()
        if hasattr(xbmcvfs, "rename"):
            if not xbmcvfs.rename(tmp_path, path):
                if xbmcvfs.exists(path):
                    xbmcvfs.delete(path)
                if not xbmcvfs.rename(tmp_path, path):
                    handle = xbmcvfs.File(path, "w")
                    handle.write(serialized)
                    handle.close()
                    xbmcvfs.delete(tmp_path)
        else:
            handle = xbmcvfs.File(path, "w")
            handle.write(serialized)
            handle.close()
    except OSError as exc:
        log(f"Failed to save cooldown cache: {exc}", xbmc.LOGWARNING)


def clear_cooldown_map() -> None:
    path = _cooldown_path()
    if xbmcvfs.exists(path):
        try:
            xbmcvfs.delete(path)
            log("Cleared unfixable cooldown cache")
        except OSError as exc:
            log(f"Failed to delete cooldown cache: {exc}", xbmc.LOGWARNING)


def is_in_cooldown(
    item: LibraryItem,
    entries: dict[str, int],
    cooldown_days: int,
    *,
    now: int | None = None,
) -> bool:
    if cooldown_days <= 0:
        return False
    ts = entries.get(_item_key(item))
    if not ts:
        return False
    current = int(time.time()) if now is None else now
    return 0 <= (current - ts) < (cooldown_days * 86400)


def mark_unfixable(
    item: LibraryItem,
    entries: dict[str, int],
    *,
    now: int | None = None,
) -> None:
    entries[_item_key(item)] = int(time.time()) if now is None else now


def unmark_unfixable(item: LibraryItem, entries: dict[str, int]) -> bool:
    return entries.pop(_item_key(item), None) is not None
