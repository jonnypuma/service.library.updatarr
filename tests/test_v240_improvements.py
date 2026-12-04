"""Tests for v2.4.0 VFS helpers, show-folder verification, sets, cooldowns, and UX."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import context_remove
import launcher
import xbmc
from lib import cooldown_store, job_store, local_fixer, nfo_xml, runner, scanner, show_folder
from lib.models import LibraryItem
from lib.settings import UpdatarrSettings
from lib.vfs import vfs_basename, vfs_dirname, vfs_join, vfs_splitext


class _DiskFile:
    def __init__(self, path: str, mode: str = "r"):
        self._f = open(path, mode, encoding="utf-8")

    def read(self):
        return self._f.read()

    def write(self, data: str):
        self._f.write(data)
        return True

    def close(self):
        self._f.close()


def test_vfs_url_helpers_and_smb_share_root_boundary():
    assert vfs_dirname("smb://nas/media/TV/Show/") == "smb://nas/media/TV"
    assert vfs_dirname("smb://nas/media/TV") == "smb://nas/media"
    assert vfs_dirname("smb://nas/media") == ""
    assert vfs_join("smb://nas/media/", "TV", "Kaiju No. 8/") == "smb://nas/media/TV/Kaiju No. 8"
    assert vfs_basename("nfs://server/export/Movies/Inception (2010)/") == "Inception (2010)"
    stem, ext = vfs_splitext("smb://nas/media/TV/Mr. Robot/Season 1")
    assert stem == "smb://nas/media/TV/Mr. Robot/Season 1"
    assert ext == ""


def test_dotted_show_folder_is_not_stripped_and_subdir_scan_verifies_show(monkeypatch, tmp_path):
    assert (
        show_folder._normalize_show_path("smb://nas/TV/Kaiju No. 8/")
        == "smb://nas/TV/Kaiju No. 8"
    )
    assert (
        show_folder._normalize_show_path("smb://nas/TV/Show/S01E01.mkv")
        == "smb://nas/TV/Show"
    )

    tv_root = tmp_path / "TV"
    wrong_dir = tv_root / "000 Wrong Show"
    right_dir = tv_root / "Some Alt Folder"
    wrong_dir.mkdir(parents=True)
    right_dir.mkdir(parents=True)
    (wrong_dir / "tvshow.nfo").write_text(
        "<tvshow><title>Wrong Show</title><tvdbid>111</tvdbid></tvshow>",
        encoding="utf-8",
    )
    (right_dir / "tvshow.nfo").write_text(
        "<tvshow><title>Target Show</title><tvdbid>999</tvdbid></tvshow>",
        encoding="utf-8",
    )

    monkeypatch.setattr(show_folder.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(nfo_xml.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(nfo_xml.xbmcvfs, "File", _DiskFile)
    monkeypatch.setattr(show_folder, "vfs_isdir", lambda p: Path(p).is_dir())
    monkeypatch.setattr(
        show_folder,
        "vfs_listdir",
        lambda p: sorted(
            [(child.name, child.is_dir()) for child in Path(p).iterdir()],
            key=lambda x: x[0],
        ),
    )
    monkeypatch.setattr(show_folder, "fetch_episodes_for_show", lambda *a, **kw: [])

    show = LibraryItem(
        "tvshow",
        42,
        title="Target Show",
        file_path=str(tv_root),
        extra={"uniqueid": {"tvdb": "999"}},
    )
    resolved = show_folder.resolve_show_media_dir(show, UpdatarrSettings())
    assert Path(resolved) == right_dir

    # Subsequent season lookup hits _SHOW_FOLDER_CACHE without calling fetch_item_details!
    monkeypatch.setattr(
        show_folder,
        "fetch_item_details",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Should have hit cache")),
    )
    season = LibraryItem("season", 420, season=1, tvshowid=42)
    assert Path(show_folder.resolve_show_media_dir(season, UpdatarrSettings())) == right_dir


def test_combination_nfo_and_single_rpc_apply_local_fixes(monkeypatch, tmp_path):
    combo_raw = (
        "\ufeff<?xml version='1.0' encoding='UTF-8'?>\n"
        "<movie><title>Combo</title><plot>From combo NFO</plot></movie>\n"
        "https://www.imdb.com/title/tt0133093/\n"
    )
    root = nfo_xml.parse_xml_root(combo_raw)
    assert root is not None
    assert root.findtext("plot") == "From combo NFO"

    movie_dir = tmp_path / "The Matrix (1999)"
    movie_dir.mkdir()
    video = movie_dir / "The Matrix.mkv"
    (movie_dir / "The Matrix.nfo").write_text(combo_raw, encoding="utf-8")
    (movie_dir / "logo.png").write_bytes(b"png")

    monkeypatch.setattr(local_fixer.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(nfo_xml.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(nfo_xml.xbmcvfs, "File", _DiskFile)

    rpc_calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        local_fixer,
        "jsonrpc",
        lambda method, params=None, *, debug=False: rpc_calls.append((method, params or {})) or {"_ok": True},
    )

    movie = LibraryItem("movie", 9, title="The Matrix", file_path=str(video), plot="", art={})
    settings = UpdatarrSettings(
        check_poster=False,
        check_fanart=False,
        check_thumb=False,
        check_clearlogo=True,
        check_plot=True,
    )

    art_ok, nfo_ok = local_fixer.apply_local_fixes(movie, settings)
    assert (art_ok, nfo_ok) == (True, True)
    assert len(rpc_calls) == 1
    method, params = rpc_calls[0]
    assert method == "VideoLibrary.SetMovieDetails"
    assert params["plot"] == "From combo NFO"
    assert params["art"]["clearlogo"].endswith("logo.png")


def test_cast_only_missing_does_not_overwrite_or_count_as_nfo_fix(monkeypatch, tmp_path):
    nfo = tmp_path / "CastMovie.nfo"
    nfo.write_text("<movie><year>2020</year><genre>Sci-Fi</genre><mpaa>PG-13</mpaa></movie>", encoding="utf-8")

    monkeypatch.setattr(local_fixer.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(nfo_xml.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(nfo_xml.xbmcvfs, "File", _DiskFile)

    rpc_calls: list = []
    monkeypatch.setattr(local_fixer, "jsonrpc", lambda *a, **kw: rpc_calls.append(a) or {"_ok": True})

    movie = LibraryItem(
        "movie",
        3,
        title="CastMovie",
        plot="Has plot",
        file_path=str(tmp_path / "CastMovie.mkv"),
        art={"poster": "p", "fanart": "f", "thumb": "t"},
        extra={"cast": []},
    )
    settings = UpdatarrSettings(
        check_poster=False,
        check_fanart=False,
        check_thumb=False,
        check_plot=False,
        check_cast=True,
    )
    assert local_fixer.apply_local_nfo(movie, settings) is False
    assert rpc_calls == []


def test_movie_set_local_fixes_and_single_paginated_episodes(monkeypatch, tmp_path):
    col_dir = tmp_path / "Star Wars Collection"
    m1_dir = col_dir / "A New Hope (1977)"
    m1_dir.mkdir(parents=True)
    (col_dir / "poster.jpg").write_bytes(b"jpg")
    (col_dir / "set.nfo").write_text("<set><overview>A galaxy far, far away.</overview></set>", encoding="utf-8")

    monkeypatch.setattr(local_fixer.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(nfo_xml.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(nfo_xml.xbmcvfs, "File", _DiskFile)

    rpc_calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        local_fixer,
        "jsonrpc",
        lambda method, params=None, *, debug=False: rpc_calls.append((method, params or {})) or {"_ok": True},
    )

    movie_set = LibraryItem(
        "set",
        88,
        title="Star Wars Collection",
        plot="",
        art={},
        extra={"member_files": [str(m1_dir / "Star Wars.mkv")]},
    )
    settings = UpdatarrSettings(check_poster=True, check_fanart=False, check_thumb=False, check_plot=True)
    assert local_fixer.apply_local_fixes(movie_set, settings) == (True, True)
    assert len(rpc_calls) == 1
    assert rpc_calls[0][0] == "VideoLibrary.SetMovieSetDetails"
    assert rpc_calls[0][1]["plot"] == "A galaxy far, far away."
    assert rpc_calls[0][1]["art"]["poster"].endswith("poster.jpg")

    # Verify full-library episode scan uses a single VideoLibrary.GetEpisodes query without tvshowid
    ep_calls: list[tuple[str, dict]] = []

    def fake_scan_rpc(method, params=None, *, debug=False):
        ep_calls.append((method, params or {}))
        if method == "VideoLibrary.GetEpisodes":
            return {"episodes": [{"episodeid": 1, "title": "Ep1", "season": 1, "episode": 1, "tvshowid": 5}]}
        return {}

    monkeypatch.setattr(scanner, "jsonrpc", fake_scan_rpc)
    eps = scanner.fetch_items_for_scope(
        UpdatarrSettings(process_movies=False, process_tvshows=False, process_episodes=True),
        scope="full",
    )
    assert len(eps) == 1
    assert eps[0].tvshowid == 5
    assert len(ep_calls) == 1
    assert "tvshowid" not in ep_calls[0][1]


def test_scan_settle_wait_and_unfixable_cooldown(monkeypatch, tmp_path):
    cd_path = tmp_path / "unfixable_cache.json"
    monkeypatch.setattr(cooldown_store, "_cooldown_path", lambda: str(cd_path))
    monkeypatch.setattr(cooldown_store.xbmcvfs, "File", _DiskFile)
    monkeypatch.setattr(cooldown_store.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(cooldown_store.xbmcvfs, "delete", lambda p: Path(p).unlink(missing_ok=True) or True)
    monkeypatch.setattr(cooldown_store.xbmcvfs, "rename", lambda s, d: Path(s).replace(d) or True)

    m1 = LibraryItem("movie", 1, title="Unfixable 1", plot="")
    m2 = LibraryItem("movie", 2, title="Unfixable 2", plot="")

    monkeypatch.setattr(runner, "fetch_items_for_scope", lambda *a, **kw: [m1, m2])
    monkeypatch.setattr(runner, "fetch_item_details", lambda item, settings: item)
    monkeypatch.setattr(runner, "apply_local_fixes", lambda item, settings: (False, False))
    monkeypatch.setattr(runner, "refresh_item", lambda item, settings: True)
    monkeypatch.setattr(runner, "save_job", lambda job: None)
    monkeypatch.setattr(runner, "clear_job", lambda: None)

    # Simulate Kodi's RefreshMovie briefly setting is_library_scanning=True after refresh_item()
    scan_states = iter([False, False, True, True, False, False, True, False])
    monkeypatch.setattr(runner, "is_library_scanning", lambda: next(scan_states, False))

    settings = UpdatarrSettings(
        check_poster=False,
        check_fanart=False,
        check_thumb=False,
        check_plot=True,
        delay_ms=0,
        unfixable_cooldown_days=7,
    )

    first = runner.run(scope="full", settings=settings)
    assert first.canceled is False
    assert first.scraper_refreshed == 2
    assert cd_path.exists()

    # Second full run skips both items via cooldown cache!
    second = runner.run(scope="full", settings=settings)
    assert second.scanned == 2
    assert second.skipped_cooldown == 2
    assert second.scraper_refreshed == 0

    # Manual context-menu run bypasses cooldown!
    monkeypatch.setattr(runner, "fetch_items_for_scope", lambda *a, **kw: [m1])
    ctx = runner.run(scope="context", item_type="movie", item_id=1, settings=settings)
    assert ctx.scraper_refreshed == 1


def test_context_remove_refreshes_container_and_clear_state_wipes_caches(monkeypatch, tmp_path):
    monkeypatch.setattr(context_remove, "is_addon_available", lambda: True)
    monkeypatch.setattr(context_remove, "get_context_item", lambda: ("movie", 10))
    monkeypatch.setattr(context_remove, "get_context_label", lambda: "Some Movie")
    monkeypatch.setattr(context_remove, "remove_from_library", lambda *a, **kw: (True, "movie"))

    context_remove.main()
    xbmc.executebuiltin.assert_called_once_with("Container.Refresh")

    job_file = tmp_path / "update_job.json"
    cd_file = tmp_path / "unfixable_cache.json"
    job_file.write_text("{}", encoding="utf-8")
    cd_file.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(job_store, "_job_path", lambda: str(job_file))
    monkeypatch.setattr(cooldown_store, "_cooldown_path", lambda: str(cd_file))
    monkeypatch.setattr(job_store.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(job_store.xbmcvfs, "delete", lambda p: Path(p).unlink(missing_ok=True) or True)
    monkeypatch.setattr(cooldown_store.xbmcvfs, "exists", lambda p: Path(p).exists())
    monkeypatch.setattr(cooldown_store.xbmcvfs, "delete", lambda p: Path(p).unlink(missing_ok=True) or True)

    launcher._execute("clear_state")
    assert not job_file.exists()
    assert not cd_file.exists()


def test_settings_xml_and_language_catalogs_are_consistent():
    root_dir = Path(__file__).resolve().parent.parent
    en_gb = (root_dir / "resources/language/resource.language.en_gb/strings.po").read_text(encoding="utf-8")
    en_us = (root_dir / "resources/language/resource.language.en_us/strings.po").read_text(encoding="utf-8")

    gb_ids = set(re.findall(r'msgctxt "#(\d+)"', en_gb))
    us_ids = set(re.findall(r'msgctxt "#(\d+)"', en_us))
    assert gb_ids == us_ids

    settings_root = ET.fromstring((root_dir / "resources/settings.xml").read_text(encoding="utf-8"))
    for el in settings_root.iter():
        for attr in ("label", "help"):
            val = el.attrib.get(attr, "").strip()
            if val.isdigit():
                assert val in gb_ids, f"Missing string #{val} referenced by {el.tag}@{attr}"
        if el.tag == "heading" and (el.text or "").strip().isdigit():
            assert el.text.strip() in gb_ids
