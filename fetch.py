"""Fetch layer — list channel uploads and download audio, via yt-dlp.

Two cheap operations:
  * channel_videos(url, limit)  -> newest uploads as {id,title,url}, NO download
  * download_audio(url, dir)    -> (audio_path, info) for one video

Plus the tiny "what have we already processed" state (seen.jsonl), so the
pipeline never re-downloads or re-summarizes a video. We grab native bestaudio
(usually .m4a) and hand it straight to faster-whisper — no re-encode, so no
ffmpeg dependency for transcription.
"""

import json
from pathlib import Path

from yt_dlp import YoutubeDL

BASE = Path(__file__).resolve().parent
CHANNELS_FILE = BASE / "channels.txt"
VIDEO_DIR = BASE / "data" / "videos"
SEEN_FILE = BASE / "data" / "seen.jsonl"


def read_channels():
    """Channel watch-list from channels.txt (skips blanks and # comments)."""
    if not CHANNELS_FILE.exists():
        return []
    out = []
    for line in CHANNELS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def _uploads_url(channel):
    """Normalize a channels.txt entry to a 'newest uploads' URL.

    '@handle'            -> https://www.youtube.com/@handle/videos
    a playlist URL       -> used as-is
    a channel URL        -> /videos tab appended if not already a tab/playlist
    """
    c = channel.strip()
    if c.startswith("@"):
        return f"https://www.youtube.com/{c}/videos"
    low = c.lower()
    if "list=" in low or "/playlist" in low:
        return c
    if "youtube.com" in low or "youtu.be" in low:
        if any(t in low for t in ("/videos", "/shorts", "/streams", "/featured")):
            return c
        return c.rstrip("/") + "/videos"
    return c  # let yt-dlp try to make sense of anything else


def channel_videos(channel, limit=10):
    """Newest `limit` uploads for a channel as [{id,title,url}], no download.

    Uses flat extraction (extract_flat) so we pull only the playlist index, not
    each video's full metadata — fast and quota-light. YouTube's /videos tab is
    newest-first, so the first `limit` entries are the most recent uploads.
    """
    url = _uploads_url(channel)
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "playlistend": limit,
    }
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    entries = info.get("entries") or []
    vids = []
    for e in entries[:limit]:
        if not e or not e.get("id"):
            continue
        vids.append({
            "id": e["id"],
            "title": e.get("title") or "(untitled)",
            "url": e.get("url") or f"https://www.youtube.com/watch?v={e['id']}",
        })
    return vids


def download_audio(url, dest_dir=VIDEO_DIR):
    """Download bestaudio for one video. Returns (Path, info_dict).

    No postprocessing/re-encode: we keep YouTube's native audio (m4a/webm/opus),
    which faster-whisper decodes directly. info_dict carries title, upload_date,
    duration, uploader, and webpage_url for the summary + link.
    """
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        "quiet": True,
        "no_warnings": True,
        "format": "bestaudio/best",
        "outtmpl": str(dest_dir / "%(id)s.%(ext)s"),
        "noplaylist": True,
    }
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = Path(ydl.prepare_filename(info))
    return path, info


# ---- processed-state (seen.jsonl): one record per fully handled video ----

def load_seen():
    """Set of video ids already processed."""
    seen = set()
    if SEEN_FILE.exists():
        for line in SEEN_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    seen.add(json.loads(line)["id"])
                except Exception:
                    continue
    return seen


def mark_seen(video_id, **extra):
    """Append a video id (+ optional metadata) to seen.jsonl."""
    SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    rec = {"id": video_id, **extra}
    with SEEN_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    # Self-test: list newest uploads for every configured channel (no download).
    for ch in read_channels():
        print(f"\n=== {ch} ===")
        for v in channel_videos(ch, limit=8):
            print(f"  {v['id']}  {v['title']}")
