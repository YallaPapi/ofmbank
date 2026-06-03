"""Orchestrator — the daily job.

For each channel in channels.txt, look at the newest --limit uploads, skip ones
already processed (data/seen.jsonl), and for each new video:

    download audio (yt-dlp) -> transcribe (faster-whisper) -> summarize (LLM)
    -> post into its topic thread in the forum supergroup -> mark seen.

Transcripts and summaries are saved under data/ as a record; the audio file is
deleted after transcription unless --keep-audio. A single video failing is logged
and skipped (not marked seen, so it's retried next run) — it never aborts the run.

Usage:
    python pipeline.py                 # newest 5 per channel, post new ones
    python pipeline.py --limit 10      # look deeper (first-run backfill)
    python pipeline.py --dry           # do everything except post to Telegram
    python pipeline.py --keep-audio    # don't delete downloaded audio
"""

import asyncio
import json
import sys
import traceback
from pathlib import Path

import fetch
import transcribe
import summarize
import extract
import wiki
import telegraph_wiki
import kb
import yt_common

BASE = Path(__file__).resolve().parent
TRANSCRIPT_DIR = BASE / "data" / "transcripts"
SUMMARY_DIR = BASE / "data" / "summaries"

DEFAULT_LIMIT = 5   # newest uploads to consider per channel each run


def _arg_int(flag, default):
    for i, a in enumerate(sys.argv):
        if a == flag and i + 1 < len(sys.argv):
            try:
                return int(sys.argv[i + 1])
            except ValueError:
                pass
    return default


def _ts(seconds):
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


def build_post(info, item, video_url):
    """Render the markdown message for one video from its summary item.

    Headline + title + summary, optional clickable timestamped key moments, and
    the watch link. Each key moment links to that exact second of the video.
    """
    title = info.get("title") or item["headline"]
    lines = [f"🎬 **{item['headline']}**", f"_{title}_", ""]
    if item["summary"]:
        lines += [item["summary"], ""]
    if item["key_moments"]:
        lines.append("**Key points**")
        for m in item["key_moments"]:
            deep = f"{video_url}{'&' if '?' in video_url else '?'}t={m['t']}s"
            lines.append(f"▪️ [{_ts(m['t'])}]({deep}) — {m['label']}")
        lines.append("")
    lines.append(f"▶️ [Watch on YouTube]({video_url})")
    return "\n".join(lines)


def _watch_url(info, fallback_id):
    return info.get("webpage_url") or f"https://www.youtube.com/watch?v={fallback_id}"


def _changed_topics(video_ids):
    """Topics that got new insights from this run's videos — the only chapters
    worth regenerating (one video's insights can span several topics)."""
    changed = set()
    with kb.connect() as conn:
        for vid in video_ids:
            for r in conn.execute(
                "SELECT DISTINCT topic FROM insights WHERE doc_id = ?",
                (f"youtube:{vid}",),
            ):
                changed.add(r[0])
    return changed


async def process_video(client, channel, topic_map, vid, keep_audio, dry):
    """Full pipeline for one video. Returns True if it was posted/handled."""
    vid_id, title, url = vid["id"], vid["title"], vid["url"]
    print(f"\n→ {vid_id}  {title}")

    audio_path, info = fetch.download_audio(url)
    print(f"   audio: {audio_path.name} ({audio_path.stat().st_size/1e6:.1f} MB)")

    # Transcribe, then ALWAYS delete the audio (finally) unless --keep-audio, so a
    # transcription failure can never leave a multi-MB file orphaned on disk.
    try:
        tr = transcribe.transcribe(audio_path)
    finally:
        if not keep_audio:
            try:
                audio_path.unlink()
            except Exception:
                pass

    tr["title"] = info.get("title") or title
    tr["video_id"] = vid_id
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    (TRANSCRIPT_DIR / f"{vid_id}.json").write_text(
        json.dumps(tr, ensure_ascii=False), encoding="utf-8")
    print(f"   transcribed: {tr['device']} {tr['duration']:.0f}s, {len(tr['segments'])} segs")

    video_url = _watch_url(info, vid_id)

    item = summarize.summarize(tr["title"], tr)
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    (SUMMARY_DIR / f"{vid_id}.json").write_text(
        json.dumps(item, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"   topic: {item['topic']}  |  {item['headline']}")

    # Knowledge layer: mine the transcript into cited insights in kb.db. Local +
    # idempotent, so it runs even in dry mode (the wiki regenerates from this).
    n_ins = extract.extract_video(
        vid_id, tr["title"], tr,
        channel=info.get("uploader") or info.get("channel"),
        url=video_url, published=info.get("upload_date"),
    )
    print(f"   extracted {n_ins} insights into kb")

    text = build_post(info, item, video_url)

    if dry:
        print("   [dry] would post:\n" + "\n".join("     " + l for l in text.splitlines()))
        return True

    topic_id = topic_map.get(item["topic"]) or topic_map.get("Other")
    await yt_common.post_to_topic(client, channel, topic_id, text)
    print(f"   posted to '{item['topic']}' (topic {topic_id})")
    return True


async def main():
    limit = _arg_int("--limit", DEFAULT_LIMIT)
    dry = "--dry" in sys.argv
    keep_audio = "--keep-audio" in sys.argv

    channels = fetch.read_channels()
    if not channels:
        print("No channels in channels.txt — nothing to do.")
        return
    seen = fetch.load_seen()
    print(f"{len(channels)} channel(s), {len(seen)} videos already processed, "
          f"limit={limit}{' (dry)' if dry else ''}.")

    async with yt_common.make_client() as client:
        channel = topic_map = None
        if not dry:
            channel = await yt_common.get_or_create_forum(client)
            topic_map = await yt_common.ensure_topics(client, channel)

        n_new = n_ok = 0
        processed_ids = []
        for ch in channels:
            print(f"\n=== {ch} ===")
            try:
                vids = fetch.channel_videos(ch, limit=limit)
            except Exception as e:
                print(f"  listing failed: {e}")
                continue
            for vid in vids:
                if vid["id"] in seen:
                    continue
                n_new += 1
                try:
                    ok = await process_video(client, channel, topic_map, vid,
                                             keep_audio, dry)
                    if ok and not dry:
                        fetch.mark_seen(vid["id"], title=vid["title"])
                        seen.add(vid["id"])
                        processed_ids.append(vid["id"])
                    n_ok += 1
                except Exception:
                    print(f"  FAILED {vid['id']} — left unseen for retry:")
                    traceback.print_exc()

    # Telegram session is now closed — safe to publish + pin (pin opens its own
    # client). Telegraph chapters edit in place (stable URLs); pinning is
    # idempotent (only new topics get a fresh pin), so the wiki self-updates.
    if processed_ids and not dry:
        changed = _changed_topics(processed_ids)   # only rewrite affected chapters
        print(f"\nRegenerating wiki for {len(changed)} affected topic(s): "
              f"{', '.join(sorted(changed)) or '(none)'}")
        wiki.generate_all(only_topics=changed)               # local markdown
        pages = telegraph_wiki.publish_pages(only_topics=changed)  # telegraph
        await telegraph_wiki.pin_links(pages)

    print(f"\nDone. {n_ok}/{n_new} new video(s) handled"
          f"{' (dry — nothing posted/marked)' if dry else ''}.")


if __name__ == "__main__":
    asyncio.run(main())
