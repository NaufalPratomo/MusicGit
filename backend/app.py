"""
FastAPI Server for YouTube Playlist Downloader.
Provides REST and SSE endpoints for analysis, downloading, live progress, and Windows Explorer actions.
"""

import asyncio
import json
import logging
import os
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import mutagen
from mutagen.id3 import ID3

from .downloader import ACTIVE_JOBS, downloader
from .library_manager import library_manager, AUDIO_EXTENSIONS
from .cover_processor import _fetch_image_bytes
from .metadata_tagger import metadata_tagger
from .discord_rpc import discord_rpc
from .updater import app_updater
from .utils import (
    browse_folder_dialog,
    get_default_music_dir,
    open_in_explorer,
    sanitize_filename,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("app")

if getattr(sys, "frozen", False):
    CONFIG_FILE = Path(sys.executable).resolve().parent / "config.json"
else:
    CONFIG_FILE = Path(__file__).resolve().parent.parent / "config.json"


def load_saved_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"Failed to read config.json: {e}")
    return {}


def write_saved_config(data: dict) -> bool:
    try:
        CONFIG_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return True
    except Exception as e:
        logger.error(f"Failed to write config.json: {e}")
        return False


@asynccontextmanager
async def lifespan(app: FastAPI):
    saved = load_saved_config()
    enabled = saved.get("discord_rpc_enabled", True)
    client_id = saved.get("discord_client_id", "1547603041497387099")
    discord_rpc.configure(client_id=client_id, enabled=enabled)
    discord_rpc.start()
    yield
    discord_rpc.stop()


app = FastAPI(title="MusicGit API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_no_cache_header(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path.lower()
    if path.endswith((".html", ".js", ".css", ".png", ".jpg", ".jpeg", ".ico")) or path == "/":
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


# Pydantic Request Models
class AnalyzeRequest(BaseModel):
    url: str


class DownloadOptions(BaseModel):
    folder_name: Optional[str] = None
    target_folder: Optional[str] = None
    folder_path: Optional[str] = None
    bitrate: Optional[str] = "192"
    filename_template: Optional[str] = "{num}. {title}-{id}.mp3"
    embed_cover: Optional[bool] = True
    save_cover_file: Optional[bool] = True
    fetch_lyrics: Optional[bool] = True
    save_lrc_file: Optional[bool] = True
    album_name: Optional[str] = None
    album_artist: Optional[str] = None
    is_compilation: Optional[bool] = None
    language: Optional[str] = None
    total_tracks: Optional[int] = None
    sync_comparison: Optional[List[Dict[str, Any]]] = None


class FixFolderTagsRequest(BaseModel):
    folder_path: str
    album_name: Optional[str] = None
    album_artist: Optional[str] = "Various Artists"


class BrowseFolderRequest(BaseModel):
    initial_dir: Optional[str] = None


class ScanFolderRequest(BaseModel):
    folder_path: str


class RepairFolderRequest(BaseModel):
    folder_path: str
    album_name: Optional[str] = None
    album_artist: Optional[str] = "Various Artists"
    is_compilation: Optional[bool] = True
    auto_fix_artists: Optional[bool] = True
    embed_local_cover: Optional[bool] = True
    fetch_missing_lyrics: Optional[bool] = True


class SyncPlaylistRequest(BaseModel):
    playlist_url: str
    folder_path: str


class SyncReorderRequest(BaseModel):
    folder_path: str
    all_comparison: List[Dict[str, Any]]
    filename_template: Optional[str] = None


class LinkRemoteRequest(BaseModel):
    folder_path: str
    remote_url: str
    playlist_title: Optional[str] = None
    auto_sync: Optional[bool] = True


class TrackItem(BaseModel):
    index: int
    id: str
    url: Optional[str] = None
    title: str
    artist: str
    album: Optional[str] = None
    duration: Optional[float] = 0
    duration_formatted: Optional[str] = "--:--"
    thumbnail: Optional[str] = ""
    selected: Optional[bool] = True
    provider: Optional[str] = "youtube"
    search_query: Optional[str] = None


class StartDownloadRequest(BaseModel):
    tracks: List[TrackItem]
    playlist_title: str
    output_base_dir: Optional[str] = None
    target_folder: Optional[str] = None
    options: DownloadOptions
    remote_url: Optional[str] = None


class SaveConfigRequest(BaseModel):
    default_music_dir: Optional[str] = None
    default_bitrate: Optional[str] = "192"
    default_template: Optional[str] = "{num}. {title}-{id}.mp3"
    theme: Optional[str] = "dark"
    language: Optional[str] = "id"
    discord_rpc_enabled: Optional[bool] = True
    discord_client_id: Optional[str] = "1547603041497387099"


class DiscordRPCUpdateRequest(BaseModel):
    title: str
    artist: Optional[str] = "Various Artists"
    album: Optional[str] = "MusicGit"
    duration: Optional[float] = 0
    current_time: Optional[float] = 0
    is_playing: Optional[bool] = True
    thumbnail: Optional[str] = ""


class OpenFolderRequest(BaseModel):
    path: str


class DownloadUpdateRequest(BaseModel):
    asset_url: str
    asset_name: str
    target_version: str


# Endpoints
@app.get("/api/config")
async def get_config():
    """Get system default config and paths, merging with config.json."""
    default_dir = get_default_music_dir()
    saved = load_saved_config()
    is_android = os.path.exists("/storage/emulated/0") or "ANDROID_STORAGE" in os.environ or "ANDROID_ROOT" in os.environ
    return {
        "default_music_dir": saved.get("default_music_dir") or default_dir,
        "default_template": saved.get("default_template") or "{num}. {title}-{id}.mp3",
        "default_bitrate": saved.get("default_bitrate") or "192",
        "theme": saved.get("theme") or "dark",
        "language": saved.get("language") or "id",
        "discord_rpc_enabled": saved.get("discord_rpc_enabled", True),
        "discord_client_id": saved.get("discord_client_id", "1547603041497387099"),
        "is_android": is_android,
        "available_templates": [
            {"label": "1. Judul-VideoID.mp3", "value": "{num}. {title}-{id}.mp3"},
            {"label": "1. Judul.mp3", "value": "{num}. {title}.mp3"},
            {"label": "01. Judul.mp3 (2 Digit)", "value": "{num2}. {title}.mp3"},
            {"label": "Artis - Judul.mp3", "value": "{artist} - {title}.mp3"},
            {"label": "1. Artis - Judul.mp3", "value": "{num}. {artist} - {title}.mp3"},
        ],
        "available_bitrates": [
            {"label": "128 kbps (Standar)", "value": "128"},
            {"label": "192 kbps (Standard HD)", "value": "192"},
            {"label": "256 kbps (High Quality)", "value": "256"},
            {"label": "320 kbps (Extreme Ultra)", "value": "320"},
        ],
    }


def dump_model(model, **kwargs):
    if hasattr(model, "model_dump"):
        return model.model_dump(**kwargs)
    return model.dict(**kwargs)


@app.post("/api/config")
async def save_config(req: SaveConfigRequest):
    """Save user config to persistent config.json file."""
    current = load_saved_config()
    update_data = dump_model(req, exclude_unset=True)
    current.update(update_data)
    ok = write_saved_config(current)
    if not ok:
        raise HTTPException(status_code=500, detail="Gagal menyimpan config.json ke disk.")

    if "discord_rpc_enabled" in update_data or "discord_client_id" in update_data:
        discord_rpc.configure(
            client_id=current.get("discord_client_id"),
            enabled=current.get("discord_rpc_enabled", True),
        )

    return {"status": "ok", "config": current}


@app.post("/api/discord-rpc/update")
async def update_discord_rpc(req: DiscordRPCUpdateRequest):
    """Update Discord Rich Presence playing activity."""
    try:
        discord_rpc.update_track(
            title=req.title,
            artist=req.artist or "",
            album=req.album or "",
            duration=req.duration or 0,
            current_time=req.current_time or 0,
            is_playing=req.is_playing if req.is_playing is not None else True,
            thumbnail=req.thumbnail or "",
        )
        return {"status": "ok"}
    except Exception as e:
        logger.warning(f"Error updating Discord RPC: {e}")
        return {"status": "error", "message": str(e)}


@app.post("/api/discord-rpc/clear")
async def clear_discord_rpc():
    """Clear Discord Rich Presence activity."""
    try:
        discord_rpc.clear()
        return {"status": "ok"}
    except Exception as e:
        logger.warning(f"Error clearing Discord RPC: {e}")
        return {"status": "error", "message": str(e)}


@app.get("/api/system/check-update")
async def check_update(force: bool = False):
    """Check GitHub Releases for newer version of MusicGit."""
    try:
        data = app_updater.check_for_updates(force=force)
        return data
    except Exception as e:
        logger.error(f"Failed checking updates: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/system/download-update")
async def download_update(req: DownloadUpdateRequest):
    """Start downloading the update asset in background thread."""
    success = app_updater.start_download(
        asset_url=req.asset_url,
        filename=req.asset_name,
        target_version=req.target_version,
    )
    if not success:
        raise HTTPException(status_code=400, detail="Pengunduhan update sedang berlangsung.")
    return {"status": "started", "message": "Pengunduhan pembaruan dimulai."}


@app.get("/api/system/update-progress")
async def update_progress():
    """Get current download progress of update asset."""
    return app_updater.get_progress()


@app.post("/api/system/install-update")
async def install_update():
    """Trigger update installation (silent install on Windows or return APK path for Android)."""
    try:
        res = app_updater.apply_update()
        return res
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/analyze")
async def analyze_url(req: AnalyzeRequest):
    """Analyze YouTube Playlist or Video URL."""
    url = req.url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="URL tidak boleh kosong.")

    try:
        data = await asyncio.to_thread(downloader.analyze_url, url)
        return data
    except Exception as e:
        logger.error(f"Failed to analyze URL {url}: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/download")
async def start_download(req: StartDownloadRequest):
    """Start background download job."""
    selected_tracks = [dump_model(t) for t in req.tracks if t.selected]
    if not selected_tracks:
        raise HTTPException(status_code=400, detail="Tidak ada lagu yang dipilih untuk didownload.")

    base_dir = req.output_base_dir or get_default_music_dir()
    job_id = str(uuid.uuid4())[:8]

    options = dump_model(req.options)
    if req.remote_url:
        options["remote_url"] = req.remote_url
    if req.target_folder and not options.get("target_folder"):
        options["target_folder"] = req.target_folder
    if not options.get("language"):
        saved = load_saved_config()
        options["language"] = saved.get("language", "id")

    try:
        downloader.start_download_job(
            job_id=job_id,
            tracks=selected_tracks,
            playlist_title=req.playlist_title,
            output_base_dir=base_dir,
            options=options,
        )
        return {"job_id": job_id, "status": "started", "total_tracks": len(selected_tracks)}
    except Exception as e:
        logger.error(f"Failed to start download job: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/job/{job_id}")
async def get_job_status(job_id: str):
    """Get snapshot of job status."""
    job = ACTIVE_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job tidak ditemukan.")
    return job


@app.get("/api/job/{job_id}/stream")
async def stream_job_progress(request: Request, job_id: str):
    """SSE endpoint for live real-time job progress."""
    job = ACTIVE_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job tidak ditemukan.")

    async def event_generator():
        last_log_count = 0
        while True:
            if await request.is_disconnected():
                break

            current_job = ACTIVE_JOBS.get(job_id)
            if not current_job:
                break

            data = {
                "status": current_job["status"],
                "overall_percent": current_job["overall_percent"],
                "speed": current_job["speed"],
                "eta": current_job["eta"],
                "completed_tracks": current_job["completed_tracks"],
                "failed_tracks": current_job["failed_tracks"],
                "total_tracks": current_job["total_tracks"],
                "current_track_index": current_job["current_track_index"],
                "current_track_title": current_job["current_track_title"],
                "tracks_status": current_job["tracks_status"],
                "target_dir": current_job["target_dir"],
                "new_logs": current_job["logs"][last_log_count:],
            }
            last_log_count = len(current_job["logs"])

            yield f"data: {json.dumps(data)}\n\n"

            if current_job["status"] in ("completed", "failed", "cancelled"):
                break

            await asyncio.sleep(0.5)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/open-folder")
async def open_folder(req: OpenFolderRequest):
    """Open folder in Windows File Explorer or native OS file manager."""
    path = req.path.strip()
    if not path:
        raise HTTPException(status_code=400, detail="Path folder kosong.")

    is_android = os.path.exists("/storage/emulated/0") or "ANDROID_STORAGE" in os.environ
    if is_android:
        return {"success": False, "message": "File Explorer tidak tersedia di Android.", "path": path}

    success = open_in_explorer(path)
    return {"success": success, "path": path}


@app.post("/api/browse-folder")
async def browse_folder(req: Optional[BrowseFolderRequest] = None):
    """Open native Windows folder dialog to choose a folder."""
    initial = req.initial_dir if req else None
    selected = await asyncio.to_thread(browse_folder_dialog, initial_dir=initial)
    return {"selected_path": selected}


@app.post("/api/scan-folder")
async def scan_folder(req: ScanFolderRequest):
    """Scan and inspect local music folder for metadata issues."""
    folder = req.folder_path.strip()
    if not folder or not os.path.exists(folder):
        raise HTTPException(status_code=400, detail="Folder tidak ditemukan.")

    res = await asyncio.to_thread(metadata_tagger.scan_folder, folder_path=folder)
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "Gagal memindai folder."))
    return res


@app.post("/api/repair-folder")
async def repair_folder(req: RepairFolderRequest):
    """Smart repair for local music folder (tags, album unity, cover, lyrics)."""
    folder = req.folder_path.strip()
    if not folder or not os.path.exists(folder):
        raise HTTPException(status_code=400, detail="Folder tidak ditemukan.")

    res = await asyncio.to_thread(
        metadata_tagger.repair_folder_metadata,
        folder_path=folder,
        album_name=req.album_name,
        album_artist=req.album_artist or "Various Artists",
        is_compilation=req.is_compilation if req.is_compilation is not None else True,
        auto_fix_artists=req.auto_fix_artists if req.auto_fix_artists is not None else True,
        embed_local_cover=req.embed_local_cover if req.embed_local_cover is not None else True,
        fetch_missing_lyrics=req.fetch_missing_lyrics if req.fetch_missing_lyrics is not None else True,
    )
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "Gagal memperbaiki folder."))
    return res


@app.post("/api/sync-playlist")
async def sync_playlist(req: SyncPlaylistRequest):
    """Compare a YouTube playlist with local folder to detect missing/new songs."""
    url = req.playlist_url.strip()
    folder = req.folder_path.strip()
    if not url:
        raise HTTPException(status_code=400, detail="URL Playlist tidak boleh kosong.")
    if not folder or not os.path.exists(folder):
        raise HTTPException(status_code=400, detail="Folder lokal tidak ditemukan.")

    try:
        res = await asyncio.to_thread(
            downloader.sync_playlist_with_folder,
            playlist_url=url,
            folder_path=folder,
        )
        return res
    except Exception as e:
        logger.error(f"Failed to sync playlist with folder: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/sync-reorder")
async def sync_reorder(req: SyncReorderRequest):
    """Reorder and renumber existing local tracks to match remote playlist order."""
    folder = req.folder_path.strip()
    if not folder or not os.path.exists(folder):
        raise HTTPException(status_code=400, detail="Folder lokal tidak ditemukan.")

    try:
        res = await asyncio.to_thread(
            downloader.reorder_synced_folder,
            folder_path=folder,
            all_comparison=req.all_comparison,
            filename_template=req.filename_template,
        )
        return {"success": True, **res}
    except Exception as e:
        logger.error(f"Failed to reorder synced folder {folder}: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/fix-tags")
async def fix_folder_tags(req: FixFolderTagsRequest):
    """Fix ID3 tags for existing folder so Windows Media Player groups it as a single album."""
    folder = req.folder_path.strip()
    if not folder or not os.path.exists(folder):
        raise HTTPException(status_code=400, detail="Folder tidak ditemukan.")

    res = await asyncio.to_thread(
        metadata_tagger.retag_folder,
        folder_path=folder,
        album_name=req.album_name,
        album_artist=req.album_artist or "Various Artists",
    )
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "Gagal memperbarui tag."))
    return res


@app.get("/api/audio-stream")
async def stream_audio(request: Request, file_path: str):
    """
    Stream downloaded audio file with RFC 7233 HTTP Range support.
    Enables instant seeking/scrubbing forward and backward without buffering delays.
    """
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="File audio tidak ditemukan.")

    file_size = os.path.getsize(file_path)
    range_header = request.headers.get("range")

    ext = Path(file_path).suffix.lower()
    mime_map = {
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".mp4": "audio/mp4",
        ".aac": "audio/aac",
        ".flac": "audio/flac",
        ".ogg": "audio/ogg",
        ".opus": "audio/opus",
        ".wav": "audio/wav",
        ".webm": "audio/webm",
    }
    media_type = mime_map.get(ext, "audio/mpeg")

    if range_header:
        # Example Range header: "bytes=1048576-" or "bytes=1048576-2097151"
        try:
            byte_range = range_header.replace("bytes=", "").split("-")
            start = int(byte_range[0]) if byte_range[0] else 0
            end = int(byte_range[1]) if len(byte_range) > 1 and byte_range[1] else file_size - 1
            start = max(0, min(start, file_size - 1))
            end = max(start, min(end, file_size - 1))
            content_length = (end - start) + 1

            def iter_file(path, offset, length, chunk_size=64 * 1024):
                with open(path, "rb") as f:
                    f.seek(offset)
                    remaining = length
                    while remaining > 0:
                        read_bytes = min(remaining, chunk_size)
                        chunk = f.read(read_bytes)
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk

            headers = {
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(content_length),
                "Content-Type": media_type,
            }
            return StreamingResponse(
                iter_file(file_path, start, content_length),
                status_code=206,
                headers=headers,
                media_type=media_type,
            )
        except Exception as e:
            logger.warning(f"Error handling Range request for {file_path}: {e}")

    # Fallback for full file request with Accept-Ranges
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(file_size),
        "Content-Type": media_type,
    }
    return FileResponse(file_path, media_type=media_type, headers=headers)


# --- MusicGit Library Endpoints ---
@app.get("/api/library/playlists")
async def get_library_playlists(base_dir: Optional[str] = None):
    """Scan and list all local playlist directories."""
    target_dir = base_dir or get_default_music_dir()
    playlists = await asyncio.to_thread(library_manager.scan_library, base_dir=target_dir)
    return playlists


@app.get("/api/library/playlist")
async def get_playlist_details(folder_path: str):
    """Get full tracklist and metadata for a specific playlist folder."""
    folder = folder_path.strip()
    if not folder or not os.path.exists(folder):
        raise HTTPException(status_code=400, detail="Folder playlist tidak ditemukan.")

    try:
        details = await asyncio.to_thread(library_manager.get_playlist_details, folder_path_str=folder)
        return details
    except Exception as e:
        logger.error(f"Failed to get playlist details for {folder}: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))


class SyncPlaylistLyricsRequest(BaseModel):
    folder_path: str
    force_refresh: Optional[bool] = False


@app.post("/api/library/playlist/sync-lyrics")
async def sync_playlist_lyrics_api(req: SyncPlaylistLyricsRequest):
    """Batch fetch/upgrade synchronized lyrics for all songs in a playlist folder."""
    folder = req.folder_path.strip()
    if not folder or not os.path.exists(folder):
        raise HTTPException(status_code=400, detail="Folder playlist tidak ditemukan.")

    try:
        res = await asyncio.to_thread(
            library_manager.sync_playlist_lyrics,
            folder_path_str=folder,
            force_refresh=bool(req.force_refresh),
        )
        return res
    except Exception as e:
        logger.error(f"Failed to sync lyrics for {folder}: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/library/link-remote")
async def link_playlist_remote(req: LinkRemoteRequest):
    """Link a local playlist folder with a remote YouTube playlist."""
    folder = req.folder_path.strip()
    url = req.remote_url.strip()
    if not folder or not os.path.exists(folder):
        raise HTTPException(status_code=400, detail="Folder playlist tidak ditemukan.")
    if not url:
        raise HTTPException(status_code=400, detail="URL Playlist YouTube tidak boleh kosong.")

    try:
        res = await asyncio.to_thread(
            library_manager.link_playlist_remote,
            folder_path=folder,
            remote_url=url,
            playlist_title=req.playlist_title,
            auto_sync=req.auto_sync if req.auto_sync is not None else True,
        )
        return res
    except Exception as e:
        logger.error(f"Failed to link remote playlist: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/library/track-lyrics")
async def get_track_lyrics(file_path: str, auto_fetch: bool = True):
    """Get synchronized or plain lyrics for a track."""
    path = file_path.strip()
    if not path or not os.path.exists(path):
        raise HTTPException(status_code=404, detail="File audio tidak ditemukan.")

    try:
        res = await asyncio.to_thread(
            library_manager.get_track_lyrics,
            file_path_str=path,
            auto_fetch_online=auto_fetch,
        )
        return res
    except Exception as e:
        logger.error(f"Failed to load lyrics for {path}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/library/track-cover")
async def get_track_cover(file_path: str):
    """Extract and stream embedded cover art from audio file."""
    path = file_path.strip()
    if not path or not os.path.exists(path):
        raise HTTPException(status_code=404, detail="File audio tidak ditemukan.")

    try:
        audio = mutagen.File(path)
        if audio and audio.tags:
            # ID3 (MP3)
            for key in audio.tags.keys():
                if key.startswith("APIC"):
                    apic = audio.tags[key]
                    return Response(content=apic.data, media_type=apic.mime or "image/jpeg")
            # MP4 (M4A)
            if "covr" in audio.tags and audio.tags["covr"]:
                covr_data = bytes(audio.tags["covr"][0])
                return Response(content=covr_data, media_type="image/jpeg")
    except Exception:
        pass

    # Fallback to local folder cover image
    folder = Path(path).parent
    for name in ["cover.jpg", "cover.png", "folder.jpg", "folder.png"]:
        img = folder / name
        if img.exists():
            return FileResponse(str(img))

    raise HTTPException(status_code=404, detail="Cover tidak ditemukan.")


@app.get("/api/library/playlist-cover")
async def get_playlist_cover(folder_path: str):
    """Get folder cover image, embedded track cover, or remote playlist cover."""
    folder = Path(folder_path.strip())
    if not folder.exists() or not folder.is_dir():
        raise HTTPException(status_code=404, detail="Folder tidak ditemukan.")

    # 1. Check existing standalone cover files
    for name in ["cover.jpg", "cover.png", "folder.jpg", "folder.png", "album.jpg", "album.png", "thumb.jpg"]:
        img = folder / name
        if img.exists() and img.is_file():
            return FileResponse(str(img))

    # 2. Try scanning audio files for embedded cover art
    audio_files = [f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS]
    for audio_f in audio_files[:10]:
        try:
            audio = mutagen.File(str(audio_f))
            if audio and audio.tags:
                # ID3 (MP3)
                for key in audio.tags.keys():
                    if key.startswith("APIC"):
                        apic = audio.tags[key]
                        try:
                            with open(folder / "cover.jpg", "wb") as f_cov:
                                f_cov.write(apic.data)
                        except Exception:
                            pass
                        return Response(content=apic.data, media_type=apic.mime or "image/jpeg")
                # MP4 (M4A)
                if "covr" in audio.tags and audio.tags["covr"]:
                    covr_data = bytes(audio.tags["covr"][0])
                    try:
                        with open(folder / "cover.jpg", "wb") as f_cov:
                            f_cov.write(covr_data)
                    except Exception:
                        pass
                    return Response(content=covr_data, media_type="image/jpeg")
        except Exception:
            pass

    # 3. Check .musicgit.json for remote thumbnail
    meta_file = folder / ".musicgit.json"
    if meta_file.exists():
        try:
            with open(meta_file, "r", encoding="utf-8") as f:
                meta = json.load(f)
                remote_thumb = meta.get("thumbnail")
                if remote_thumb:
                    img_bytes = _fetch_image_bytes(remote_thumb)
                    if img_bytes:
                        try:
                            with open(folder / "cover.jpg", "wb") as f_cov:
                                f_cov.write(img_bytes)
                        except Exception:
                            pass
                        return Response(content=img_bytes, media_type="image/jpeg")
        except Exception:
            pass

    raise HTTPException(status_code=404, detail="Cover playlist tidak ditemukan.")


# Serve Frontend Static Assets (Supports PyInstaller frozen bundle, Chaquopy Android, and standard dev)
if getattr(sys, "frozen", False):
    frontend_dir = Path(sys._MEIPASS) / "frontend"
else:
    candidates = [
        Path(__file__).parent.parent / "frontend",
        Path(__file__).parent / "frontend",
        Path(__file__).parent.parent / "python" / "frontend",
    ]
    frontend_dir = next((c for c in candidates if c.exists()), candidates[0])


@app.get("/")
@app.get("/index.html")
async def serve_index():
    index_file = frontend_dir / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    raise HTTPException(status_code=404, detail="index.html tidak ditemukan.")


if frontend_dir.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
