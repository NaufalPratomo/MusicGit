"""
Core Downloader Engine for YouTube Playlist Downloader.
Clean & Professional Edition.
"""

import asyncio
import logging
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional

import yt_dlp

from .cover_processor import cover_processor
from .lyrics_fetcher import lyrics_fetcher
from .metadata_tagger import metadata_tagger
from .utils import get_ffmpeg_path, sanitize_filename
from .audio_matcher import audio_matcher
from .providers import get_provider_for_url

logger = logging.getLogger("downloader")

ACTIVE_JOBS: Dict[str, Dict[str, Any]] = {}


class PlaylistDownloader:
    def __init__(self):
        self.executor = ThreadPoolExecutor(max_workers=2)

    def analyze_url(self, url: str) -> Dict[str, Any]:
        """
        Analyze URL from supported providers (YouTube, Spotify, Deezer, Apple Music, SoundCloud)
        and extract tracklist and metadata.
        """
        provider = get_provider_for_url(url)
        res = provider.extract_tracklist(url)

        tracks = res.get("tracks", [])
        for t in tracks:
            t["duration_formatted"] = self._format_duration(t.get("duration", 0))
            t["selected"] = True

        unique_artists = list(dict.fromkeys(t["artist"] for t in tracks if t.get("artist") and t["artist"] != "Unknown Artist"))
        if len(unique_artists) == 1:
            suggested_album_artist = unique_artists[0]
            is_compilation = False
        else:
            suggested_album_artist = "Various Artists"
            is_compilation = len(tracks) > 1

        is_playlist = res.get("type") == "playlist" or len(tracks) > 1
        cover_thumb = res.get("cover_url") or (tracks[0]["thumbnail"] if tracks else "")

        return {
            "is_playlist": is_playlist,
            "playlist_id": res.get("id", ""),
            "title": res.get("title", "Music Playlist"),
            "uploader": suggested_album_artist,
            "track_count": len(tracks),
            "thumbnail": cover_thumb,
            "album_artist": suggested_album_artist,
            "is_compilation": is_compilation,
            "provider": res.get("provider", provider.name),
            "tracks": tracks,
        }

    def start_download_job(
        self,
        job_id: str,
        tracks: List[Dict[str, Any]],
        playlist_title: str,
        output_base_dir: str,
        options: Dict[str, Any],
    ) -> str:
        """
        Start a background download job for selected tracks.
        """
        target_dir = options.get("target_folder") or options.get("folder_path")
        if not target_dir:
            folder_name = sanitize_filename(options.get("folder_name") or playlist_title)
            norm_base = os.path.normpath(output_base_dir) if output_base_dir else ""
            if norm_base and (
                os.path.basename(norm_base).lower() == folder_name.lower()
                or os.path.basename(norm_base).lower() == sanitize_filename(playlist_title).lower()
            ):
                target_dir = norm_base
            else:
                target_dir = os.path.join(output_base_dir, folder_name)
        else:
            target_dir = os.path.normpath(target_dir)
            folder_name = os.path.basename(target_dir)

        os.makedirs(target_dir, exist_ok=True)

        job_state = {
            "job_id": job_id,
            "playlist_title": playlist_title,
            "folder_name": folder_name,
            "target_dir": target_dir,
            "status": "running",
            "total_tracks": len(tracks),
            "completed_tracks": 0,
            "failed_tracks": 0,
            "current_track_index": 0,
            "current_track_title": "",
            "overall_percent": 0.0,
            "speed": "0 KB/s",
            "eta": "0s",
            "logs": [],
            "tracks_status": {
                t["id"]: {
                    "index": t["index"],
                    "title": t["title"],
                    "artist": t["artist"],
                    "status": "queued",
                    "progress": 0.0,
                    "file_path": None,
                    "error": None,
                }
                for t in tracks
            },
        }

        ACTIVE_JOBS[job_id] = job_state

        thread = threading.Thread(
            target=self._run_download_process,
            args=(job_id, tracks, target_dir, options),
            daemon=True,
        )
        thread.start()
        return job_id

    def _run_download_process(
        self,
        job_id: str,
        tracks: List[Dict[str, Any]],
        target_dir: str,
        options: Dict[str, Any],
    ):
        job = ACTIVE_JOBS[job_id]
        bitrate = str(options.get("bitrate", "192"))
        filename_template = options.get("filename_template", "{num}. {title}-{id}.mp3")
        embed_cover = options.get("embed_cover", True)
        save_cover_file = options.get("save_cover_file", True)
        fetch_lyrics = options.get("fetch_lyrics", True)
        save_lrc_file = options.get("save_lrc_file", True)
        album_name = options.get("album_name") or job["playlist_title"]
        album_artist = options.get("album_artist")
        if not album_artist:
            unique_artists = {t.get("artist") for t in tracks if t.get("artist")}
            album_artist = "Various Artists" if len(unique_artists) > 1 else (list(unique_artists)[0] if unique_artists else "Various Artists")
        is_compilation = options.get("is_compilation", True if len(tracks) > 1 else False)

        lang = str(options.get("language") or "").lower()
        if not lang or lang not in ("en", "id"):
            try:
                import json
                from pathlib import Path
                cfg_p = Path(__file__).resolve().parent.parent / "config.json"
                if cfg_p.exists():
                    cfg_data = json.loads(cfg_p.read_text(encoding="utf-8"))
                    lang = cfg_data.get("language", "id")
            except Exception:
                lang = "id"
        is_en = (lang == "en")

        if is_en:
            self._add_log(job, f"[Download] Starting download of {len(tracks)} tracks to: {target_dir}")
            self._add_log(job, f"[Configuration] Format: MP3 {bitrate} kbps | Album: '{album_name}' | Album Artist: '{album_artist}'")
        else:
            self._add_log(job, f"[Download] Memulai proses {len(tracks)} lagu ke: {target_dir}")
            self._add_log(job, f"[Konfigurasi] Format: MP3 {bitrate} kbps | Album: '{album_name}' | Artis Album: '{album_artist}'")

        playlist_cover_saved = False

        for idx, track in enumerate(tracks, start=1):
            track_id = str(track["id"])
            safe_track_id = sanitize_filename(track_id)
            track_num = track.get("index", idx)
            title = track.get("title", "Unknown Title")
            artist = track.get("artist", "Unknown Artist")
            provider_name = track.get("provider", "youtube")
            thumb_url = track.get("thumbnail", "")

            # Resolve video audio URL if from Spotify / Deezer / Apple Music
            video_url = track.get("url") or ""
            if provider_name in ["spotify", "deezer", "apple_music"] or track.get("search_query"):
                if is_en:
                    self._add_log(job, f"[{idx}/{len(tracks)}] Searching best audio on YouTube: {artist} - {title}...")
                else:
                    self._add_log(job, f"[{idx}/{len(tracks)}] Mencocokkan audio di YouTube: {artist} - {title}...")
                matched = audio_matcher.match_track(track)
                if matched:
                    video_url = matched
            elif not video_url:
                video_url = f"https://www.youtube.com/watch?v={track_id}"

            job["current_track_index"] = idx
            job["current_track_title"] = f"{artist} - {title}"
            track_state = job["tracks_status"][track_id]
            track_state["status"] = "downloading"
            self._update_overall_progress(job)

            if is_en:
                self._add_log(job, f"[{idx}/{len(tracks)}] Downloading: {artist} - {title} ({track_id})")
            else:
                self._add_log(job, f"[{idx}/{len(tracks)}] Mengunduh: {artist} - {title} ({track_id})")

            final_filename = metadata_tagger.format_filename(
                template=filename_template,
                track_number=track_num,
                title=title,
                artist=artist,
                video_id=safe_track_id,
            )
            final_mp3_path = os.path.join(target_dir, final_filename)
            raw_out_path = os.path.join(target_dir, f"{safe_track_id}.%(ext)s")
            expected_intermediate_mp3 = os.path.join(target_dir, f"{safe_track_id}.mp3")

            try:
                def progress_hook(d):
                    if d["status"] == "downloading":
                        p_str = d.get("_percent_str", "0%").strip()
                        p_str = re.sub(r"\x1b\[[0-9;]*m", "", p_str)
                        try:
                            val = float(p_str.replace("%", "").strip())
                            track_state["progress"] = val
                        except Exception:
                            pass
                        
                        speed_str = d.get("_speed_str", "").strip()
                        if speed_str:
                            job["speed"] = re.sub(r"\x1b\[[0-9;]*m", "", speed_str)
                        
                        eta_str = d.get("_eta_str", "").strip()
                        if eta_str:
                            job["eta"] = re.sub(r"\x1b\[[0-9;]*m", "", eta_str)
                        self._update_overall_progress(job)
                    elif d["status"] == "finished":
                        track_state["status"] = "converting"

                ffmpeg_path = get_ffmpeg_path()

                ydl_opts = {
                    "format": "bestaudio/best" if ffmpeg_path else "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio/best",
                    "outtmpl": raw_out_path,
                    "progress_hooks": [progress_hook],
                    "quiet": True,
                    "no_warnings": True,
                    "nocheckcertificate": True,
                    "geo_bypass": True,
                    "socket_timeout": 30,
                    "retries": 10,
                    "fragment_retries": 10,
                    "http_headers": {
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
                        "Accept-Language": "en-US,en;q=0.9",
                    },
                }

                node_path = shutil.which("node")
                if node_path:
                    ydl_opts["js_runtimes"] = {"node": {"path": node_path}}

                if ffmpeg_path:
                    ydl_opts["ffmpeg_location"] = ffmpeg_path
                    ydl_opts["postprocessors"] = [
                        {
                            "key": "FFmpegExtractAudio",
                            "preferredcodec": "mp3",
                            "preferredquality": bitrate,
                        }
                    ]

                info_dict = None
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info_dict = ydl.extract_info(video_url, download=True)

                # Auto-resolve artist / title if Unknown Artist
                if (not artist or artist.lower() in ["unknown artist", "unknown", ""]) and info_dict:
                    fetched_artist = (
                        info_dict.get("artist")
                        or info_dict.get("creator")
                        or info_dict.get("channel")
                        or info_dict.get("uploader")
                    )
                    if fetched_artist:
                        clean_fetched = metadata_tagger.strip_video_tags(fetched_artist)
                        clean_fetched = re.sub(r"\s*-\s*Topic$", "", clean_fetched, flags=re.IGNORECASE).strip()
                        if clean_fetched:
                            artist = clean_fetched
                            track_state["artist"] = artist
                            job["current_track_title"] = f"{artist} - {title}"
                            if is_en:
                                self._add_log(job, f"[Metadata] Auto-detected artist: {artist}")
                            else:
                                self._add_log(job, f"[Metadata] Menemukan artis otomatis: {artist}")

                # Locate downloaded intermediate file (.mp3, .m4a, .webm, .opus, etc.)
                intermediate_file = None
                if os.path.exists(expected_intermediate_mp3):
                    intermediate_file = expected_intermediate_mp3
                else:
                    for f in os.listdir(target_dir):
                        if track_id in f and not f.endswith((".part", ".ytdl", ".temp", ".jpg", ".png", ".lrc", ".json")):
                            intermediate_file = os.path.join(target_dir, f)
                if not intermediate_file or not os.path.exists(intermediate_file):
                    raise FileNotFoundError(f"File audio hasil unduhan tidak ditemukan untuk {video_url}")

                actual_ext = os.path.splitext(intermediate_file)[1].lstrip(".").lower() or "mp3"
                if actual_ext == "mp4":
                    actual_ext = "m4a"

                # Update final filename with resolved metadata and actual extension
                final_filename = metadata_tagger.format_filename(
                    template=filename_template,
                    track_number=track_num,
                    title=title,
                    artist=artist,
                    video_id=track_id,
                    ext=actual_ext,
                )
                final_audio_path = os.path.join(target_dir, final_filename)

                if os.path.abspath(intermediate_file) != os.path.abspath(final_audio_path):
                    if os.path.exists(final_audio_path):
                        try:
                            os.remove(final_audio_path)
                        except Exception:
                            pass
                    os.rename(intermediate_file, final_audio_path)

                # 2. Process Cover Art
                cover_bytes = None
                if embed_cover:
                    effective_thumb = thumb_url or (info_dict.get("thumbnail") if info_dict else None) or f"https://img.youtube.com/vi/{track_id}/hqdefault.jpg"
                    track_state["status"] = "tagging"
                    cover_save_path = None
                    target_cover_file = os.path.join(target_dir, "cover.jpg")
                    if save_cover_file and (not playlist_cover_saved or not os.path.exists(target_cover_file)):
                        cover_save_path = target_cover_file

                    cover_bytes = cover_processor.process_thumbnail(
                        effective_thumb, output_path=cover_save_path
                    )
                    if cover_bytes or os.path.exists(target_cover_file):
                        playlist_cover_saved = True

                # 3. Fetch Lyrics
                lyrics_text = None
                if fetch_lyrics:
                    track_state["status"] = "lyrics"
                    lyrics_res = lyrics_fetcher.fetch_lyrics(
                        title=title,
                        artist=artist,
                        album=album_name,
                        duration=track.get("duration"),
                    )
                    lyrics_text = lyrics_res.get("synced_lyrics") or lyrics_res.get("plain_lyrics") or lyrics_res.get("lyrics")
                    synced_lrc = lyrics_res.get("synced_lyrics") or lyrics_res.get("synced_lrc")
                    if save_lrc_file and synced_lrc:
                        lrc_filename = os.path.splitext(final_filename)[0] + ".lrc"
                        lrc_path = os.path.join(target_dir, lrc_filename)
                        try:
                            with open(lrc_path, "w", encoding="utf-8") as f_lrc:
                                f_lrc.write(synced_lrc)
                        except Exception as e:
                            logger.error(f"Failed to save .lrc: {e}")

                # 4. Apply complete Metadata Tags
                track_state["status"] = "tagging"
                metadata_tagger.apply_tags(
                    file_path=final_audio_path,
                    track_number=track_num,
                    title=title,
                    artist=artist,
                    album=album_name,
                    album_artist=album_artist,
                    is_compilation=is_compilation,
                    total_tracks=len(tracks),
                    year=time.strftime("%Y"),
                    genre="Music",
                    cover_bytes=cover_bytes,
                    lyrics_text=lyrics_text,
                )

                track_state["status"] = "completed"
                track_state["progress"] = 100.0
                track_state["file_path"] = final_audio_path
                job["completed_tracks"] += 1
                if is_en:
                    self._add_log(job, f"[Done] [{idx}/{len(tracks)}]: {final_filename}")
                else:
                    self._add_log(job, f"[Selesai] [{idx}/{len(tracks)}]: {final_filename}")

            except Exception as e:
                logger.error(f"Error downloading track {track_id}: {e}", exc_info=True)
                track_state["status"] = "failed"
                track_state["error"] = str(e)
                job["failed_tracks"] += 1
                if is_en:
                    self._add_log(job, f"[Failed] [{title}]: {e}")
                else:
                    self._add_log(job, f"[Gagal] [{title}]: {e}")

            self._update_overall_progress(job)

        if job["completed_tracks"] > 0:
            job["status"] = "completed"
        elif job["failed_tracks"] > 0:
            job["status"] = "failed"
        else:
            job["status"] = "completed"

        job["overall_percent"] = 100.0
        job["speed"] = "Done" if is_en else "Selesai"
        job["eta"] = "0s"
        if is_en:
            self._add_log(
                job,
                f"[All Complete] Succeeded: {job['completed_tracks']}, Failed: {job['failed_tracks']}. Location: {target_dir}",
            )
        else:
            self._add_log(
                job,
                f"[Selesai Semua] Berhasil: {job['completed_tracks']}, Gagal: {job['failed_tracks']}. Lokasi: {target_dir}",
            )

        # Auto-create or update .musicgit.json in playlist folder
        try:
            from .library_manager import library_manager
            remote_url = options.get("remote_url")
            playlist_title = job.get("playlist_title") or album_name
            if remote_url:
                library_manager.link_playlist_remote(
                    folder_path=target_dir,
                    remote_url=remote_url,
                    playlist_title=playlist_title,
                    auto_sync=True,
                )
            library_manager.update_sync_timestamp(target_dir, time.strftime("%Y-%m-%dT%H:%M:%SZ"))
        except Exception as e:
            logger.warning(f"Failed to auto-link .musicgit.json in {target_dir}: {e}")

    def _update_overall_progress(self, job: Dict[str, Any]):
        total = job["total_tracks"]
        if total == 0:
            job["overall_percent"] = 100.0
            return

        total_progress = 0.0
        for t_state in job["tracks_status"].values():
            if t_state["status"] == "completed":
                total_progress += 100.0
            elif t_state["status"] == "failed":
                total_progress += 100.0
            else:
                total_progress += t_state.get("progress", 0.0)

        job["overall_percent"] = round(total_progress / total, 1)

    def _add_log(self, job: Dict[str, Any], message: str):
        timestamp = time.strftime("%H:%M:%S")
        log_entry = f"[{timestamp}] {message}"
        job["logs"].append(log_entry)
        if len(job["logs"]) > 200:
            job["logs"].pop(0)

    def _format_duration(self, seconds: Optional[float]) -> str:
        if not seconds:
            return "--:--"
        mins = int(seconds // 60)
        secs = int(seconds % 60)
        return f"{mins}:{secs:02d}"

    def sync_playlist_with_folder(self, playlist_url: str, folder_path: str) -> Dict[str, Any]:
        """
        Compare a YouTube Playlist with an existing local music folder.
        Identifies which songs already exist locally and which are new and missing.
        """
        playlist_data = self.analyze_url(playlist_url)
        folder_scan = metadata_tagger.scan_folder(folder_path)

        if not folder_scan.get("success"):
            raise ValueError(folder_scan.get("error", "Gagal memindai folder lokal."))

        local_files = folder_scan.get("files", [])
        
        # Build lookup set of existing video IDs and normalized title strings
        existing_ids = set()
        local_titles = []

        for f in local_files:
            if f.get("youtube_id"):
                existing_ids.add(f["youtube_id"])
            # Normalize title for fallback matching
            clean_t = re.sub(r"[^a-zA-Z0-9]", "", (f.get("title") or f.get("file") or "").lower())
            if clean_t:
                local_titles.append((clean_t, f["file"]))

        new_tracks = []
        existing_tracks = []
        all_comparison = []

        playlist_tracks = playlist_data.get("tracks", [])
        for track in playlist_tracks:
            v_id = track.get("id")
            norm_title = re.sub(r"[^a-zA-Z0-9]", "", (track.get("title") or "").lower())
            
            is_existing = False
            matching_file = None

            # 1. Match by YouTube ID
            if v_id and v_id in existing_ids:
                is_existing = True
                for f in local_files:
                    if f.get("youtube_id") == v_id:
                        matching_file = f["file"]
                        break
            
            # 2. Match by normalized title if ID not matched
            if not is_existing and norm_title and len(norm_title) >= 4:
                for lt, fname in local_titles:
                    if norm_title in lt or lt in norm_title:
                        is_existing = True
                        matching_file = fname
                        break

            item_info = {
                **track,
                "is_existing": is_existing,
                "matching_file": matching_file,
            }

            all_comparison.append(item_info)
            if is_existing:
                existing_tracks.append(item_info)
            else:
                new_tracks.append(item_info)

        return {
            "success": True,
            "playlist_title": playlist_data.get("title", "YouTube Playlist"),
            "playlist_uploader": playlist_data.get("uploader", "YouTube"),
            "playlist_thumbnail": playlist_data.get("thumbnail", ""),
            "folder_path": folder_path,
            "folder_name": folder_scan.get("folder_name", ""),
            "total_playlist_tracks": len(playlist_tracks),
            "total_local_tracks": len(local_files),
            "existing_count": len(existing_tracks),
            "new_count": len(new_tracks),
            "new_tracks": new_tracks,
            "existing_tracks": existing_tracks,
            "all_comparison": all_comparison,
            "album_artist": playlist_data.get("album_artist", "Various Artists"),
        }


downloader = PlaylistDownloader()

