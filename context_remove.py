# -*- coding: utf-8 -*-
"""Context menu: remove library entry without deleting media files."""

from __future__ import annotations

import xbmc
import xbmcgui

from lib.addon_guard import ADDON_ID, is_addon_available
from lib.context_item import get_context_item, get_context_label
from lib.library_remove import remove_from_library
from lib.settings import addon_name, localized, read_settings


def main() -> None:
    if not is_addon_available():
        xbmc.log(f"[{ADDON_ID}] context remove ignored: add-on not installed", xbmc.LOGINFO)
        return

    item_type, item_id = get_context_item()
    if not item_type or not item_id:
        xbmcgui.Dialog().notification(
            addon_name(),
            localized(32075, "Could not determine library item."),
            xbmcgui.NOTIFICATION_ERROR,
            4000,
        )
        return

    label = get_context_label() or f"{item_type} #{item_id}"
    if not xbmcgui.Dialog().yesno(
        localized(32070, "Remove from library"),
        localized(
            32071,
            'Remove "%s" from the Kodi video library?\n\nFiles on disk are not deleted.',
        )
        % label,
    ):
        return

    settings = read_settings()
    ok, detail = remove_from_library(item_type, item_id, debug=settings.debug_log)
    if ok:
        xbmc.executebuiltin("Container.Refresh")
        xbmcgui.Dialog().notification(
            addon_name(),
            localized(32072, "Removed from library: %s") % label,
            xbmcgui.NOTIFICATION_INFO,
            5000,
        )
        return

    xbmcgui.Dialog().ok(
        addon_name(),
        localized(32073, "Could not remove %s:\n%s") % (label, detail),
    )


if __name__ == "__main__":
    xbmc.log(f"[{ADDON_ID}] context remove triggered", xbmc.LOGINFO)
    try:
        if is_addon_available():
            main()
    except RuntimeError:
        xbmc.log(f"[{ADDON_ID}] context remove ignored: add-on unavailable", xbmc.LOGINFO)
    except Exception as exc:
        xbmc.log(f"[{ADDON_ID}] context remove error: {exc}", xbmc.LOGERROR)
        try:
            xbmcgui.Dialog().ok(
                addon_name(),
                localized(32073, "Could not remove %s:\n%s") % ("", exc),
            )
        except RuntimeError:
            pass
