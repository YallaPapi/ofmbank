"""Summary layer — one LLM call turns a transcript into a postable item.

summarize(title, transcript) -> {
    "topic":   one of topics.TOPICS (normalized; never invented),
    "headline": short bold-able line,
    "summary":  2-4 sentence plain-English recap,
    "key_moments": [{"t": <seconds:int>, "label": <str>}, ...]  # may be empty
}

The model is given the transcript with [mm:ss] timestamps so the key-moment
times are real offsets into the video (used to build clickable &t= deep links).
"""

import json
import re

import synth
import topics

MAX_TRANSCRIPT_CHARS = 45_000   # keep the prompt bounded on very long videos
MAX_TOKENS = 900

SYSTEM = (
    "You summarize YouTube videos about OnlyFans management (OFM) for a topic-"
    "sorted feed. You are accurate and concise, you never invent facts not in the "
    "transcript, and you write plain, readable English with zero fluff or "
    "clickbait. You always return ONE valid JSON object and nothing else."
)

PROMPT = """Below is the transcript of a YouTube video, with [mm:ss] timestamps.

Title: {title}

Pick the SINGLE best-fitting topic for this video from this fixed list (use the
exact name on the left; if nothing fits well, use "{other}"):
{menu}

Then write the summary. Return ONE JSON object, no markdown, with these keys:
  "topic":    exact topic name from the list above
  "headline": one punchy line (<= 10 words) capturing the core point — no emoji
  "summary":  ONE short sentence (max ~20 words) saying what the video is about.
              An instant "what's this" line. Not a paragraph.
  "key_moments": 4-7 objects {{"t": <seconds as integer>, "label": "<SHORT scannable
                 point, 3-8 words, like a headline not a sentence>"}}
                 Each is one useful point, in order, written terse and skimmable
                 (e.g. "Hire VAs to run traffic", not a full explanatory sentence).
                 Keep real specifics (numbers/names) but cut all filler. t is taken
                 from the [mm:ss] timestamps. Fewer than 4 only for a very short video.

Transcript:
{transcript}
"""


def _ts(seconds):
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


def _timestamped(segments):
    """Render segments as '[mm:ss] text' lines for the prompt."""
    return "\n".join(f"[{_ts(s['start'])}] {s['text']}" for s in segments)


def _extract_json(text):
    """Pull the first JSON object out of an LLM reply (tolerates code fences)."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    m = re.search(r"\{.*\}", text, flags=re.DOTALL)   # first {...} blob
    if m:
        return json.loads(m.group(0))
    raise ValueError(f"No JSON object in model reply: {text[:200]!r}")


def summarize(title, transcript):
    """transcript: dict from transcribe.transcribe (has 'segments').
    Returns the normalized item dict described in the module docstring."""
    body = _timestamped(transcript["segments"])
    if len(body) > MAX_TRANSCRIPT_CHARS:
        body = body[:MAX_TRANSCRIPT_CHARS] + "\n[transcript truncated]"

    prompt = PROMPT.format(
        title=title,
        other=topics.OTHER_TOPIC,
        menu=topics.classifier_menu(),
        transcript=body,
    )
    raw = synth.write(prompt, max_tokens=MAX_TOKENS, system=SYSTEM)
    data = _extract_json(raw)

    # Largest real offset in the transcript — the model sometimes invents
    # timestamps past the end of the video, which would make dead &t= links.
    max_t = max((s["end"] for s in transcript["segments"]), default=0.0)

    # Normalize / sanitize so downstream posting can trust the shape.
    moments = []
    for m in (data.get("key_moments") or []):
        try:
            t = int(float(m["t"]))
        except Exception:
            continue
        label = str(m.get("label", "")).strip()
        if label and 0 <= t <= max_t + 5:   # drop out-of-range (hallucinated) times
            moments.append({"t": t, "label": label})

    return {
        "topic": topics.normalize(data.get("topic")),
        "headline": str(data.get("headline", "")).strip() or title,
        "summary": str(data.get("summary", "")).strip(),
        "key_moments": moments,
    }


if __name__ == "__main__":
    # Self-test against a previously saved transcript json, if given.
    import sys
    if len(sys.argv) < 2:
        print("usage: python summarize.py <transcript.json>")
        sys.exit(1)
    tr = json.loads(open(sys.argv[1], encoding="utf-8").read())
    item = summarize(tr.get("title", "(unknown)"), tr)
    print(json.dumps(item, ensure_ascii=False, indent=2))
