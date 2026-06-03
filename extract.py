"""Insight extraction — turn one transcript into cited, topic-tagged knowledge.

Distinct from summarize.py: that writes the short Telegram FEED post; this mines
the transcript for durable, atomic KNOWLEDGE UNITS that accumulate into the wiki.
A single video yields several insights, each tagged with a topic and a
timestamped source link back to the exact spot in the video.

extract_video(video_id, title, transcript, channel, url, published) -> int
    extracts, stores in kb.db (replacing any prior insights for the video),
    returns the number of insights stored.
"""

import json
import re

import kb
import synth
import topics

MAX_TRANSCRIPT_CHARS = 45_000
MAX_TOKENS = 3800        # ~18 insights with claim+detail; avoids truncation
MAX_INSIGHTS = 18

SYSTEM = (
    "You build a knowledge base about OnlyFans management (OFM) by extracting "
    "concrete, reusable insights from video transcripts. You capture tactics, "
    "rules, tools, numbers, and lessons — not chit-chat. You never invent facts "
    "not in the transcript. You always return ONE valid JSON array and nothing else."
)

PROMPT = """Below is a video transcript with [mm:ss] timestamps.

Title: {title}

Extract the durable, reusable INSIGHTS — the things worth keeping in a knowledge
base: tactics, rules of thumb, tools/services named, processes, prices/numbers,
mistakes to avoid, and concrete lessons. Skip greetings, self-promo, and filler.

For each insight, assign the single best-fitting topic from this fixed list (use
the exact name; if nothing fits, use "{other}"):
{menu}

Return ONE JSON array of up to {maxn} objects, each:
  {{"topic": "<exact topic name>",
    "claim":  "<the insight as ONE short, self-contained sentence — what to know/do>",
    "detail": "<optional: the specific how/why/numbers/names, 1 sentence; else "">",
    "t": <integer seconds, taken from the nearest [mm:ss] where this is discussed>}}

Rules:
- One idea per object. Make claims specific and standalone (a reader sees only the
  claim, not the video).
- Keep real specifics (tool names, dollar amounts, counts) in claim or detail.
- t must come from the transcript's timestamps. Order by t.

Transcript:
{transcript}
"""


def _ts(seconds):
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


def _timestamped(segments):
    return "\n".join(f"[{_ts(s['start'])}] {s['text']}" for s in segments)


def _extract_json_array(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data
    except Exception:
        pass
    # Salvage: parse each flat {...} object individually. Tolerates a truncated
    # array (output hit the token cap) by keeping whatever objects completed.
    objs = []
    for m in re.finditer(r"\{[^{}]*\}", text, flags=re.DOTALL):
        try:
            objs.append(json.loads(m.group(0)))
        except Exception:
            continue
    if not objs:
        raise ValueError(f"No JSON objects in model reply: {text[:200]!r}")
    return objs


def extract_video(video_id, title, transcript, channel=None, url=None, published=None):
    """Extract insights from a transcript dict and store them in kb.db."""
    base_url = url or f"https://www.youtube.com/watch?v={video_id}"
    body = _timestamped(transcript["segments"])
    if len(body) > MAX_TRANSCRIPT_CHARS:
        body = body[:MAX_TRANSCRIPT_CHARS] + "\n[transcript truncated]"

    prompt = PROMPT.format(
        title=title, other=topics.OTHER_TOPIC, menu=topics.classifier_menu(),
        maxn=MAX_INSIGHTS, transcript=body,
    )
    raw = synth.write(prompt, max_tokens=MAX_TOKENS, system=SYSTEM)
    data = _extract_json_array(raw)

    max_t = max((s["end"] for s in transcript["segments"]), default=0.0)
    insights = []
    for d in data:
        claim = str(d.get("claim", "")).strip()
        if not claim:
            continue
        topic = topics.normalize(d.get("topic"))
        try:
            t = int(float(d["t"]))
        except Exception:
            t = None
        if t is not None and not (0 <= t <= max_t + 5):
            t = None
        src = base_url
        if t is not None:
            src = f"{base_url}{'&' if '?' in base_url else '?'}t={t}s"
        detail = str(d.get("detail", "")).strip() or None
        insights.append({"topic": topic, "claim": claim, "detail": detail,
                         "t": t, "source_url": src})

    with kb.connect() as conn:
        kb.upsert_document(
            conn, doc_id=f"youtube:{video_id}", source_type="youtube",
            title=title, url=base_url, channel=channel, published=published,
            duration=transcript.get("duration"),
        )
        kb.replace_insights(conn, f"youtube:{video_id}", insights)
    return len(insights)


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("usage: python extract.py <transcript.json>")
        sys.exit(1)
    tr = json.loads(open(sys.argv[1], encoding="utf-8").read())
    vid = tr.get("video_id") or "unknown"
    n = extract_video(vid, tr.get("title", "(unknown)"), tr)
    print(f"stored {n} insights for {vid}")
    with kb.connect() as conn:
        print(kb.stats(conn))
