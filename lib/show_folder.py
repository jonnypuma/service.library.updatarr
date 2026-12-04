"""Resolve the on-disk TV show folder when Kodi's file path is wrong."""

from __future__ import annotations

import re

import xbmc
import xbmcvfs

from lib.jsonrpc import log
from lib.models import LibraryItem
from lib.nfo_xml import read_nfo_root
from lib.scanner import fetch_episodes_for_show, fetch_item_details
from lib.settings import UpdatarrSettings
from lib.verbose_log import verbose_log
from lib.vfs import (
    vfs_basename,
    vfs_dirname,
    vfs_isdir,
    vfs_join,
    vfs_listdir,
    vfs_path,
    vfs_rstrip,
    vfs_splitext,
)

_SHOW_FOLDER_CACHE: dict[int, str] = {}
_TVSHOW_NFO_NAME = "tvshow.nfo"
_FLAT_SEASON_NFO_RE = re.compile(r"^season\d+\.nfo$", re.IGNORECASE)
_YEAR_SUFFIX_RE = re.compile(r"\s*\(\d{4}\)\s*$")
_NON_ALNUM_RE = re.compile(r"[\W_]+", re.UNICODE)
_MAX_PARENT_WALK = 6
_MEDIA_FILE_EXTS = frozenset(
    {
        ".mkv",
        ".mp4",
        ".avi",
        ".m4v",
        ".mov",
        ".wmv",
        ".ts",
        ".m2ts",
        ".iso",
        ".img",
        ".strm",
        ".disc",
        ".nfo",
        ".mpg",
        ".mpeg",
        ".webm",
        ".flv",
        ".ogm",
        ".divx",
    }
)
_ID_TAG_MAP = {
    "tvdbid": "tvdb",
    "imdbid": "imdb",
    "tmdbid": "tmdb",
    "tvmazeid": "tvmaze",
    "imdb": "imdb",
}


def clear_show_folder_cache() -> None:
    _SHOW_FOLDER_CACHE.clear()


def _normalize_show_path(file_path: str) -> str:
    if not file_path or file_path.startswith("videodb://"):
        return ""
    path = vfs_rstrip(file_path)
    _, ext = vfs_splitext(path)
    if ext and ext.lower() in _MEDIA_FILE_EXTS:
        return vfs_dirname(path)
    return path


def _tvshow_nfo_path(folder: str) -> str:
    return vfs_join(folder, _TVSHOW_NFO_NAME)


def _has_tvshow_nfo(folder: str) -> bool:
    return bool(folder) and xbmcvfs.exists(_tvshow_nfo_path(folder))


def _has_season_nfo(folder: str) -> bool:
    if not folder or not vfs_isdir(folder):
        return False
    if xbmcvfs.exists(vfs_join(folder, "season.nfo")):
        return True
    for name, is_dir in vfs_listdir(folder):
        if not is_dir and _FLAT_SEASON_NFO_RE.match(name):
            return True
    return False


def _walk_up_for_show_folder(start_dir: str, settings: UpdatarrSettings) -> str:
    """Walk parents from an episode folder, looking for tvshow.nfo and season.nfo markers."""
    current = vfs_rstrip(start_dir)
    for depth in range(_MAX_PARENT_WALK):
        if not current:
            break

        has_tvshow = _has_tvshow_nfo(current)
        has_season = _has_season_nfo(current)
        verbose_log(
            settings,
            f"Show folder walk depth {depth} at {vfs_path(current)}: "
            f"tvshow.nfo={'yes' if has_tvshow else 'no'} season.nfo={'yes' if has_season else 'no'}",
        )

        if has_tvshow:
            return current

        if has_season:
            parent = vfs_dirname(current)
            if parent and _has_tvshow_nfo(parent):
                verbose_log(
                    settings,
                    f"Show folder from parent of season folder: {vfs_path(parent)}",
                )
                return parent

        current = vfs_dirname(current)

    return ""


def _folder_from_episodes(tvshowid: int, settings: UpdatarrSettings) -> str:
    episodes = fetch_episodes_for_show(tvshowid, settings)
    for episode in episodes:
        if not episode.file_path or episode.file_path.startswith("videodb://"):
            continue
        episode_dir = vfs_dirname(episode.file_path)
        found = _walk_up_for_show_folder(episode_dir, settings)
        if found:
            return found
    return ""


def _normalize_title_key(name: str) -> str:
    stripped = _YEAR_SUFFIX_RE.sub("", (name or "").strip())
    return _NON_ALNUM_RE.sub("", stripped).casefold()


def _folder_from_title_subdir(base: str, title: str) -> str:
    if not base or not title:
        return ""
    candidate = vfs_join(base, title)
    if _has_tvshow_nfo(candidate):
        return candidate

    target_key = _normalize_title_key(title)
    if not target_key or not vfs_isdir(base):
        return ""

    for name, is_dir in vfs_listdir(base):
        if not is_dir:
            continue
        if _normalize_title_key(name) == target_key:
            sub = vfs_join(base, name)
            if _has_tvshow_nfo(sub):
                return sub
    return ""


def _nfo_matches_show(nfo_path: str, show: LibraryItem) -> bool:
    root = read_nfo_root(nfo_path)
    if root is None:
        return False

    show_uids = show.extra.get("uniqueid") if isinstance(show.extra, dict) else None
    if isinstance(show_uids, dict) and show_uids:
        nfo_uids: dict[str, str] = {}
        for node in root.findall("./uniqueid"):
            uid_type = (node.attrib.get("type") or "").strip().lower()
            if uid_type and node.text and node.text.strip():
                nfo_uids[uid_type] = node.text.strip()
        for tag, uid_type in _ID_TAG_MAP.items():
            node = root.find(f"./{tag}")
            if node is not None and node.text and node.text.strip():
                nfo_uids.setdefault(uid_type, node.text.strip())
        for provider, val in show_uids.items():
            if val and nfo_uids.get(provider.lower()) == str(val):
                return True

    target_key = _normalize_title_key(show.title)
    if not target_key:
        return False
    for tag in ("title", "originaltitle"):
        node = root.find(f"./{tag}")
        if node is not None and node.text and _normalize_title_key(node.text) == target_key:
            return True
    return False


def _folder_from_subdir_scan(base: str, show: LibraryItem, settings: UpdatarrSettings) -> str:
    if not base or not vfs_isdir(base):
        return ""

    nfo_subdirs: list[str] = []
    for name, is_dir in vfs_listdir(base):
        if not is_dir:
            continue
        candidate = vfs_join(base, name)
        nfo_path = _tvshow_nfo_path(candidate)
        if not xbmcvfs.exists(nfo_path):
            continue
        nfo_subdirs.append(candidate)
        if _nfo_matches_show(nfo_path, show):
            verbose_log(settings, f"Show folder resolved via verified subdir scan: {vfs_path(candidate)}")
            return candidate

    # Safe wrapper layout (e.g. "TV/Show Title/Series/tvshow.nfo") where base itself is named after the show.
    if (
        len(nfo_subdirs) == 1
        and show.title
        and _normalize_title_key(vfs_basename(base)) == _normalize_title_key(show.title)
    ):
        verbose_log(settings, f"Show folder resolved via single wrapper subdir: {vfs_path(nfo_subdirs[0])}")
        return nfo_subdirs[0]

    return ""


def is_suspect_tvshow_source_path(kodi_path: str, resolved_path: str) -> bool:
    """True when Kodi's stored path looks like a TV source root, not the show folder."""
    if not kodi_path or not resolved_path:
        return False
    kodi_norm = vfs_rstrip(kodi_path)
    resolved_norm = vfs_rstrip(resolved_path)
    if kodi_norm == resolved_norm:
        return False
    return not _has_tvshow_nfo(kodi_norm) and _has_tvshow_nfo(resolved_norm)


def tvshow_path_warning(show: LibraryItem, settings: UpdatarrSettings) -> str | None:
    """Return a warning when Kodi's tvshow.path likely breaks scraper refresh."""
    if show.item_type != "tvshow":
        return None
    kodi_path = _normalize_show_path(show.file_path)
    if not kodi_path:
        return None
    resolved = resolve_show_media_dir(show, settings)
    if not is_suspect_tvshow_source_path(kodi_path, resolved):
        return None
    return (
        f"Kodi tvshow.path is {vfs_path(kodi_path)} but media is under {vfs_path(resolved)}; "
        "scraper refresh may not read local season/show NFOs — use Kodi Information → Refresh, "
        "or remove and re-add the show so the stored path is corrected"
    )


def log_tvshow_path_warning(
    show: LibraryItem,
    settings: UpdatarrSettings,
    *,
    context: str = "",
) -> None:
    message = tvshow_path_warning(show, settings)
    if not message:
        return
    prefix = f"{context}: " if context else ""
    log(f"{prefix}{message}", xbmc.LOGWARNING)
    verbose_log(settings, f"[path] {prefix}{message}")


def _show_record_for_item(item: LibraryItem, settings: UpdatarrSettings) -> LibraryItem | None:
    if item.item_type == "tvshow":
        return item
    if item.tvshowid:
        return fetch_item_details(LibraryItem("tvshow", item.tvshowid), settings)
    return None


def resolve_show_media_dir(item: LibraryItem, settings: UpdatarrSettings) -> str:
    """Return the folder containing tvshow.nfo for a show/season, when possible."""
    lookup_id = item.item_id if item.item_type == "tvshow" else item.tvshowid
    if lookup_id and lookup_id in _SHOW_FOLDER_CACHE:
        return _SHOW_FOLDER_CACHE[lookup_id]

    show = _show_record_for_item(item, settings)
    if not show:
        return _normalize_show_path(item.file_path)

    tvshowid = show.item_id
    if tvshowid in _SHOW_FOLDER_CACHE:
        return _SHOW_FOLDER_CACHE[tvshowid]

    base = _normalize_show_path(show.file_path)
    resolved = ""

    if base and _has_tvshow_nfo(base):
        resolved = base
        verbose_log(settings, f"Show folder from Kodi file path: {vfs_path(resolved)}")

    if not resolved and tvshowid:
        resolved = _folder_from_episodes(tvshowid, settings)
        if resolved:
            verbose_log(settings, f"Show folder resolved via episode paths: {vfs_path(resolved)}")

    if not resolved and base and show.title:
        resolved = _folder_from_title_subdir(base, show.title)
        if resolved:
            verbose_log(
                settings,
                f"Show folder resolved via title subfolder '{show.title}': {vfs_path(resolved)}",
            )

    if not resolved and base:
        resolved = _folder_from_subdir_scan(base, show, settings)

    if not resolved:
        resolved = base
        if base:
            verbose_log(
                settings,
                f"Show folder fallback to Kodi path (no tvshow.nfo found): {vfs_path(base)}",
            )

    if tvshowid and resolved:
        _SHOW_FOLDER_CACHE[tvshowid] = resolved

    if show.item_type == "tvshow" and is_suspect_tvshow_source_path(base, resolved):
        log_tvshow_path_warning(show, settings, context="show folder resolve")

    return resolved
