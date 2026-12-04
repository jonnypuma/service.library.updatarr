"""Resilient XML reader for Kodi NFO files (supports UTF-8 BOM and Combination NFOs)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import xbmc
import xbmcvfs

from lib.jsonrpc import log

_ROOT_TAG_RE = re.compile(
    r"<(movie|tvshow|episodedetails|season|musicvideo|set)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)


def parse_xml_root(raw: str) -> ET.Element | None:
    """Parse an NFO string into an ElementTree root, tolerating BOMs and trailing URLs."""
    cleaned = raw.lstrip("\ufeff").strip()
    if not cleaned:
        return None
    try:
        return ET.fromstring(cleaned)
    except ET.ParseError:
        match = _ROOT_TAG_RE.search(cleaned)
        if not match:
            return None
        try:
            return ET.fromstring(match.group(0))
        except ET.ParseError:
            return None


def read_nfo_root(path: str) -> ET.Element | None:
    """Read and parse an NFO file via xbmcvfs, returning the XML root element or None."""
    if not path or not xbmcvfs.exists(path):
        return None
    try:
        handle = xbmcvfs.File(path)
        raw = handle.read()
        handle.close()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
    except (OSError, ValueError) as exc:
        log(f"Failed to read NFO {path}: {exc}", xbmc.LOGWARNING)
        return None

    root = parse_xml_root(raw)
    if root is None:
        log(f"Failed to parse NFO {path}: invalid XML", xbmc.LOGWARNING)
    return root
