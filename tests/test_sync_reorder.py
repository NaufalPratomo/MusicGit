"""
Tests for playlist sync matching, short/non-Latin titles, MUSICGIT_ID tracking,
and remote-order renumbering/reordering.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import asyncio
from mutagen.id3 import ID3
from mutagen.mp3 import MP3

from backend.app import StartDownloadRequest, SyncReorderRequest, start_download, sync_reorder
from backend.downloader import downloader
from backend.library_manager import library_manager
from backend.metadata_tagger import metadata_tagger


def _make_dummy_mp3(path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg") or str(Path(__file__).resolve().parent.parent / "ffmpeg.exe")
    if os.path.exists(ffmpeg):
        subprocess.run(
            [ffmpeg, "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "0.2", "-b:a", "128k", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
    else:
        path.write_bytes(b"dummy mp3")


def test_sync_matching_short_non_latin_and_no_false_positive(monkeypatch):
    """
    Verify:
    - Short titles like 'Dia' (3 chars) and non-Latin titles like '夜に駆ける' match existing files.
    - 'Pulang' does NOT falsely match 'Jalan Pulang'.
    - MUSICGIT_ID embedded in ID3 or .musicgit.json track_map matches even without {id} in filename.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        pl = Path(tmpdir)
        f_dia = pl / "02. Dia.mp3"
        f_pulang = pl / "05. Pulang.mp3"
        f_jp = pl / "06. 夜に駆ける.mp3"
        f_by_id = pl / "07. Custom Renamed Track.mp3"

        _make_dummy_mp3(f_dia)
        _make_dummy_mp3(f_pulang)
        _make_dummy_mp3(f_jp)
        _make_dummy_mp3(f_by_id)

        metadata_tagger.apply_id3_tags(str(f_dia), 2, "Dia", "Sheila Majid", "indo city chill")
        metadata_tagger.apply_id3_tags(str(f_pulang), 5, "Pulang", "Float", "indo city chill")
        metadata_tagger.apply_id3_tags(str(f_jp), 6, "夜に駆ける", "YOASOBI", "indo city chill")
        metadata_tagger.apply_id3_tags(
            str(f_by_id), 7, "Different Local Name", "Artist", "indo city chill", track_id="YT_ID_999"
        )

        # Also test non-MP3 (.m4a) discovery via track_map
        f_m4a = pl / "08. M4A Song.m4a"
        f_m4a.write_bytes(b"dummy m4a")
        library_manager.update_track_map(str(pl), track_entries={"08. M4A Song.m4a": "YT_M4A_111"})

        fake_remote = {
            "title": "indo city chill",
            "uploader": "User",
            "thumbnail": "",
            "album_artist": "Various Artists",
            "tracks": [
                {"index": 1, "id": "YT_NEW_1", "title": "Jalan Pulang", "artist": "Yura Yunita"},
                {"index": 2, "id": "YT_DIA", "title": "Dia", "artist": "Sheila Majid"},
                {"index": 3, "id": "YT_PULANG", "title": "Pulang", "artist": "Float"},
                {"index": 4, "id": "YT_JP", "title": "夜に駆ける", "artist": "YOASOBI"},
                {"index": 5, "id": "YT_ID_999", "title": "Remote Original Name", "artist": "Artist"},
                {"index": 6, "id": "YT_M4A_111", "title": "M4A Song", "artist": "Artist"},
            ],
        }
        monkeypatch.setattr(downloader, "analyze_url", lambda url: fake_remote)

        res = downloader.sync_playlist_with_folder("https://youtube.com/playlist?list=PLTEST", str(pl))
        assert res["existing_count"] == 5, f"Expected 5 existing, got {res['existing_count']}"
        assert res["new_count"] == 1, f"Expected 1 new ('Jalan Pulang'), got {res['new_tracks']}"
        assert res["new_tracks"][0]["title"] == "Jalan Pulang"
        assert res["new_tracks"][0]["index"] == 1

        comp_by_id = {c["id"]: c for c in res["all_comparison"]}
        assert comp_by_id["YT_DIA"]["is_existing"] is True
        assert comp_by_id["YT_DIA"]["matching_file"] == "02. Dia.mp3"
        assert comp_by_id["YT_PULANG"]["is_existing"] is True
        assert comp_by_id["YT_JP"]["is_existing"] is True
        assert comp_by_id["YT_ID_999"]["is_existing"] is True
        assert comp_by_id["YT_M4A_111"]["is_existing"] is True


def test_reorder_synced_folder_and_lrc_and_numeric_sort():
    """
    Verify two-phase atomic renumbering swaps numbers without collisions, moves .lrc files,
    updates TRCK tags, migrates .musicgit.json track_map, and sorts Library tracks numerically.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        pl = Path(tmpdir)
        f1 = pl / "01. Old First.mp3"
        f2 = pl / "02. Old Second.mp3"
        f10 = pl / "10. Old Tenth.mp3"
        _make_dummy_mp3(f1)
        _make_dummy_mp3(f2)
        _make_dummy_mp3(f10)
        (pl / "01. Old First.lrc").write_text("[00:01.00] First", encoding="utf-8")
        (pl / "02. Old Second.lrc").write_text("[00:01.00] Second", encoding="utf-8")

        metadata_tagger.apply_id3_tags(str(f1), 1, "Old First", "A", "PL", total_tracks=3)
        metadata_tagger.apply_id3_tags(str(f2), 2, "Old Second", "B", "PL", total_tracks=3)
        metadata_tagger.apply_id3_tags(str(f10), 10, "Old Tenth", "C", "PL", total_tracks=3)
        library_manager.update_track_map(
            str(pl),
            track_entries={
                "01. Old First.mp3": "ID1",
                "02. Old Second.mp3": "ID2",
                "10. Old Tenth.mp3": "ID10",
            },
        )

        # Remote playlist puts Old Tenth at #1, New Track at #2, Old First at #3, Old Second at #4
        comparison = [
            {"index": 1, "id": "ID10", "is_existing": True, "matching_file": "10. Old Tenth.mp3"},
            {"index": 2, "id": "ID_NEW", "is_existing": False, "matching_file": None},
            {"index": 3, "id": "ID1", "is_existing": True, "matching_file": "01. Old First.mp3"},
            {"index": 4, "id": "ID2", "is_existing": True, "matching_file": "02. Old Second.mp3"},
        ]

        res = downloader.reorder_synced_folder(str(pl), comparison, filename_template="{num2}. {title}.mp3")
        assert res["renamed_count"] == 3
        assert (pl / "01. Old Tenth.mp3").exists()
        assert (pl / "03. Old First.mp3").exists()
        assert (pl / "03. Old First.lrc").exists()
        assert (pl / "04. Old Second.mp3").exists()
        assert (pl / "04. Old Second.lrc").exists()
        assert not (pl / "02. Old Second.mp3").exists()

        # Check TRCK ID3 tag updated
        audio3 = MP3(str(pl / "03. Old First.mp3"), ID3=ID3)
        assert str(audio3.tags.get("TRCK")) == "3/4"

        # Check .musicgit.json track_map migrated
        meta = library_manager._read_musicgit_meta(pl)
        assert meta["track_map"]["01. Old Tenth.mp3"] == "ID10"
        assert meta["track_map"]["03. Old First.mp3"] == "ID1"
        assert meta["track_map"]["04. Old Second.mp3"] == "ID2"

        # Check LibraryManager sorts numerically even for 1-digit + 2-digit names (e.g. 1..10)
        (pl / "2. Unpadded Two.mp3").write_bytes(b"dummy")
        (pl / "10. Unpadded Ten.mp3").write_bytes(b"dummy")
        details = library_manager.get_playlist_details(str(pl))
        names = [t["file_name"] for t in details["tracks"]]
        assert names.index("2. Unpadded Two.mp3") < names.index("10. Unpadded Ten.mp3")


def test_api_sync_reorder_and_download_options(monkeypatch):
    monkeypatch.setattr(downloader, "_run_download_process", lambda *args, **kwargs: None)

    with tempfile.TemporaryDirectory() as tmpdir:
        pl = Path(tmpdir)
        (pl / "05. Song A.mp3").write_bytes(b"dummy")

        res_reorder = asyncio.run(
            sync_reorder(
                SyncReorderRequest(
                    folder_path=str(pl),
                    all_comparison=[
                        {"index": 1, "id": "IDA", "is_existing": True, "matching_file": "05. Song A.mp3"}
                    ],
                    filename_template="{num2}. {title}.mp3",
                )
            )
        )
        assert res_reorder["success"] is True
        assert res_reorder["renamed_count"] == 1
        assert (pl / "01. Song A.mp3").exists()

        res_dl = asyncio.run(
            start_download(
                StartDownloadRequest(
                    tracks=[{"id": "NEW1", "index": 2, "title": "New Song", "artist": "Artist", "selected": True}],
                    playlist_title="Test",
                    output_base_dir=str(pl),
                    target_folder=str(pl),
                    options={
                        "folder_name": "Test",
                        "target_folder": str(pl),
                        "total_tracks": 2,
                        "sync_comparison": [
                            {"index": 1, "id": "IDA", "is_existing": True, "matching_file": "01. Song A.mp3"},
                            {"index": 2, "id": "NEW1", "is_existing": False, "matching_file": None},
                        ],
                    },
                )
            )
        )
        assert res_dl["status"] == "started"


if __name__ == "__main__":
    class _MiniMonkey:
        def setattr(self, obj, name, val):
            setattr(obj, name, val)

    mp = _MiniMonkey()
    test_sync_matching_short_non_latin_and_no_false_positive(mp)
    test_reorder_synced_folder_and_lrc_and_numeric_sort()
    test_api_sync_reorder_and_download_options(mp)
    print("ALL SYNC REORDER TESTS PASSED!")
