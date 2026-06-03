"""Wiki builder — turn stored insights into living, cited Markdown topic pages.

For each topic, the LLM ORGANIZES and DEDUPES the insights into clean sections,
but it never writes the links: it returns, per bullet, which source insights it
used (by index), and code renders the real timestamped citation links. So the
prose is the LLM's, the citations are always accurate (same split of duties as
digest.py's clickable handles).

Output: wiki/<slug>.md per topic with insights, plus wiki/index.md. These
Markdown files are the durable knowledge base — readable now, and ready to feed a
static site (MkDocs/Quartz) later, or a Telegram surface.
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import kb
import synth
import topics

BASE = Path(__file__).resolve().parent
WIKI_DIR = BASE / "wiki"
MAX_TOKENS = 8000   # big topics (100+ insights) produce a large sectioned JSON

SYSTEM = (
    "You are the editor of an OnlyFans-management (OFM) knowledge wiki. You "
    "organize raw extracted insights into a clean, deduplicated, well-structured "
    "topic page. You merge duplicates, group related points under clear headings, "
    "and write tight, skimmable bullets. You never add facts that aren't in the "
    "provided insights. You always return ONE valid JSON object and nothing else."
)

PROMPT = """Topic: {topic}

Here are the extracted insights for this topic, each with an index in [brackets].
Some overlap or repeat — that's expected.

{insights}

Organize them into a clean wiki page. Return ONE JSON object:
{{
  "intro": "<1-2 sentence plain overview of what this topic covers>",
  "sections": [
    {{
      "heading": "<short section heading, Title Case>",
      "points": [
        {{"lead": "<2-4 word BOLD anchor — the gist of the point at a glance>",
          "text": "<the point, <= 18 words, picks up after the lead — no fluff>",
          "sources": [<indices of the insight(s) this bullet is based on>]}}
      ]
    }}
  ]
}}

The lead+text should read together, e.g. lead "Warm up accounts" + text "for
7-10 days before posting to avoid instant bans."

Rules:
- Merge duplicates/near-duplicates into ONE point citing all relevant indices.
- Merge aggressively. Aim for the ~25-35 MOST useful points total across the
  whole page (not one per insight) — this is a curated reference, not a dump.
- Group into 4-8 sections; order sections most-useful first. Short headings.
- Every point MUST cite at least one source index. Use only the indices shown.
- Keep specifics (tools, numbers, names). Cut greetings/promo/filler.
- Each lead must be distinct and concrete (not "Tip 1"/"Note") so the page scans.
"""


def _ts(seconds):
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


def _slug(topic):
    return re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")


def _extract_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if m:
            return json.loads(m.group(0))
    raise ValueError(f"No JSON object in wiki reply: {text[:200]!r}")


_MONTHS = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def fmt_date(published):
    """A YYYYMMDD / ISO date -> 'Mon YYYY' (e.g. 'Jun 2026'); '' if unknown."""
    if not published:
        return ""
    digits = "".join(ch for ch in str(published) if ch.isdigit())
    if len(digits) >= 6:
        y, m = digits[0:4], int(digits[4:6])
        return f"{_MONTHS[m]} {y}" if 1 <= m <= 12 else y
    return ""


def date_span(insights):
    """'Jan 2026–Jun 2026' (or single month) covering the cited sources; '' if none."""
    keys = []
    for ins in insights:
        d = "".join(ch for ch in str(ins.get("doc_published") or "") if ch.isdigit())[:8]
        if len(d) >= 6:
            keys.append(d)
    if not keys:
        return ""
    lo, hi = fmt_date(min(keys)), fmt_date(max(keys))
    return lo if lo == hi else f"{lo}–{hi}"


def cite_label(ins):
    """Inline citation label: WHO said it + WHEN — e.g. 'Will Mammone, Mar 2026'.
    The link still jumps to the exact moment; full video titles live in Sources.
    Falls back to timestamp/'src' if channel and date are both unknown."""
    parts = []
    ch = (ins.get("doc_channel") or "").strip()
    if ch:
        parts.append(ch)
    d = fmt_date(ins.get("doc_published"))
    if d:
        parts.append(d)
    if parts:
        return ", ".join(parts)
    return _ts(ins["t"]) if ins.get("t") is not None else "src"


# Inline markup: **bold**, *italic*, and (Channel, Mon YYYY) citations.
_INLINE_RE = re.compile(
    r"\*\*(?P<b>.+?)\*\*"
    r"|\*(?P<i>[^*\n]+?)\*"
    r"|(?P<cite>\([^()]*?,\s*[A-Za-z]{3,9}\.?\s+(?:19|20)\d{2}\))"
)


def _norm_channel(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def build_cite_map(sources):
    """{(normalized channel, 'Mon YYYY'): video_url} for linking citations."""
    m = {}
    for s in sources or []:
        if s.get("url") and s.get("date"):
            m[(_norm_channel(s["channel"]), s["date"])] = s["url"]
    return m


def _lookup_cite(cite_text, cite_map):
    """Match a '(Channel, Mon YYYY)' parenthetical to a source URL, or None."""
    inner = cite_text.strip()[1:-1]
    if "," not in inner:
        return None
    chan, date = inner.rsplit(",", 1)
    chan_n, date = _norm_channel(chan), date.strip()
    if (chan_n, date) in cite_map:
        return cite_map[(chan_n, date)]
    for (c, d), url in cite_map.items():        # fuzzy: same date, channel prefix
        if d == date and (c.startswith(chan_n) or chan_n.startswith(c)):
            return url
    return None


def parse_inline(text, cite_map=None):
    """Tokenize inline markup. Returns tokens:
    ('text',s) | ('b',s) | ('i',s) | ('link',text,url)."""
    cite_map = cite_map or {}
    tokens, pos = [], 0
    for m in _INLINE_RE.finditer(text):
        if m.start() > pos:
            tokens.append(("text", text[pos:m.start()]))
        if m.group("b") is not None:
            tokens.append(("b", m.group("b")))
        elif m.group("i") is not None:
            tokens.append(("i", m.group("i")))
        else:
            cite = m.group("cite")
            url = _lookup_cite(cite, cite_map)
            tokens.append(("link", cite, url) if url else ("text", cite))
        pos = m.end()
    if pos < len(text):
        tokens.append(("text", text[pos:]))
    return tokens or [("text", text)]


def inline_to_nodes(text, cite_map=None):
    """Render inline markup to Telegraph child nodes (text + b/i/a)."""
    out = []
    for t in parse_inline(text, cite_map):
        if t[0] == "text":
            out.append(t[1])
        elif t[0] == "b":
            out.append({"tag": "b", "children": [t[1]]})
        elif t[0] == "i":
            out.append({"tag": "i", "children": [t[1]]})
        elif t[0] == "link":
            out.append({"tag": "a", "attrs": {"href": t[2]}, "children": [t[1]]})
    return out or [""]


def inline_to_markdown(text, cite_map=None):
    """Render inline markup back to Markdown (citations become [text](url))."""
    parts = []
    for t in parse_inline(text, cite_map):
        if t[0] == "text":
            parts.append(t[1])
        elif t[0] == "b":
            parts.append(f"**{t[1]}**")
        elif t[0] == "i":
            parts.append(f"*{t[1]}*")
        elif t[0] == "link":
            parts.append(f"[{t[1]}]({t[2]})")
    return "".join(parts)


def _sources_list(insights):
    """Unique videos behind a topic, newest first: [{channel,title,date,url,pub}]."""
    seen, out = set(), []
    for ins in insights:
        key = ins.get("doc_url") or ins.get("doc_title")
        if not key or key in seen:
            continue
        seen.add(key)
        pub = "".join(c for c in str(ins.get("doc_published") or "") if c.isdigit())
        out.append({"channel": ins.get("doc_channel") or "",
                    "title": ins.get("doc_title") or "(untitled)",
                    "date": fmt_date(ins.get("doc_published")),
                    "url": ins.get("doc_url") or "", "pub": pub})
    out.sort(key=lambda s: s["pub"], reverse=True)
    return out


def _citation(ins):
    url = ins.get("source_url") or ins.get("doc_url") or ""
    label = cite_label(ins)
    return f"[{label}]({url})" if url else label


def build_topic_data(conn, topic):
    """Return a structured page dict for a topic, or None if it has no insights.

    Shape (renderer-agnostic — feeds both Markdown and Telegraph):
      {topic, intro, n_insights, n_videos, updated, span,
       sections: [{heading, points: [{lead, text, cites: [insight dict,...]}]}]}
    Each cite is the full insight row (claim, t, source_url, doc_title,
    doc_published), so a renderer can build whatever citation form it wants.
    """
    insights = kb.insights_for_topic(conn, topic)
    if not insights:
        return None

    listing = []
    for idx, ins in enumerate(insights):
        line = f"[{idx}] {ins['claim']}"
        if ins.get("detail"):
            line += f" — {ins['detail']}"
        listing.append(line)

    raw = synth.write(
        PROMPT.format(topic=topic, insights="\n".join(listing)),
        max_tokens=MAX_TOKENS, system=SYSTEM,
    )
    data = _extract_json(raw)
    now = datetime.now(timezone.utc)

    sections = []
    for sec in data.get("sections", []):
        heading = str(sec.get("heading", "")).strip()
        points = []
        for pt in sec.get("points", []):
            text = str(pt.get("text", "")).strip()
            if not text:
                continue
            cites = [insights[i] for i in pt.get("sources", [])
                     if isinstance(i, int) and 0 <= i < len(insights)]
            points.append({"lead": str(pt.get("lead", "")).strip(),
                           "text": text, "cites": cites})
        if points:
            sections.append({"heading": heading, "points": points})

    return {
        "topic": topic,
        "intro": str(data.get("intro", "")).strip(),
        "n_insights": len(insights),
        "n_videos": len({ins.get("doc_title") for ins in insights}),
        "updated": f"{now:%Y-%m-%d}",
        "span": date_span(insights),
        "sections": sections,
        "sources": _sources_list(insights),
    }


TRANSCRIPT_DIR = BASE / "data" / "transcripts"
CHAPTER_MAX_TOKENS = 8000
CORPUS_CHAR_CAP = 200_000      # ~50k tokens of transcript fed per chapter
PER_VIDEO_CHAR_CAP = 24_000    # trim any single transcript so one video can't hog it

CHAPTER_SYSTEM = (
    "You write the chapters of a detailed OnlyFans-management (OFM) knowledge "
    "wiki — long-form, readable reference prose, like a well-written textbook. You "
    "synthesize across multiple source videos into flowing paragraphs that explain "
    "the how and the why, not bullet lists. You use ONLY what the transcripts "
    "actually say — never invent facts, numbers, or tools. When sources disagree "
    "you say so and attribute each side. You always return ONE valid JSON object."
)

CHAPTER_PROMPT = """You are writing the **{topic}** chapter of an OFM knowledge wiki.

It must be DETAILED, long-form prose someone can sit and read to actually learn
the topic — like a book chapter, not a list of one-liners. Explain reasoning,
give the concrete steps/numbers/tool names/examples that the speakers actually
give, and connect ideas across the different creators.

Below are transcripts from {n} videos on this topic. Each block is labeled with
its source (channel and date).

{corpus}

Write the chapter. Return ONE JSON object:
{{
  "intro": "<2-3 SHORT sentences overview. Not a paragraph block.>",
  "sections": [
    {{"heading": "<section title, Title Case — keep it simple, mostly letters>",
      "key_points": [
        {{"lead": "<2-4 word bold anchor>",
          "text": "<ONE sentence summarizing this takeaway, <= 18 words>"}}
      ],
      "body": "<detailed prose broken into SHORT paragraphs. Separate every
               paragraph with a blank line. Explain thoroughly across several
               short paragraphs.>"}}
  ]
}}

The key_points are a skim summary shown at the TOP of the page; clicking one jumps
the reader down to this section's full explanation in the body. Give each section
1-3 key_points capturing its main takeaways (lead + one-sentence summary).

FORMATTING (this matters — it must be readable):
- SHORT paragraphs: 2-4 sentences each, max ~80 words. Break any longer
  explanation into multiple paragraphs separated by a blank line. NEVER write a
  giant block of text.
- Each section = several short paragraphs, not one long one.
- Use **bold** (markdown double-asterisks) on the KEY specifics a reader scans
  for: tool/service/product names (e.g. **Proxy Cheap**, **AdsPower**), exact
  numbers and thresholds (e.g. **5-7 days**, **20 posts/day**, **$2 per account**),
  and the few most important terms. Bold the handful that matter per paragraph —
  not whole sentences, not everything. Use *italics* sparingly for emphasis.

CITATIONS (do this right):
- Cite a source as (Channel, Mon YYYY), using the EXACT channel name and date as
  written in that source's "###" header above (so the citation can be linked).
- Cite each distinct source AT MOST ONCE per paragraph. Do NOT repeat the same
  (Channel, date) after every sentence — citing the same video 3 times in one
  paragraph is wrong. One citation per source per paragraph is enough.
- If a whole paragraph comes from one source, put a single citation at its end.

CONTENT:
- Substantive and specific. Prefer concrete detail actually stated (exact steps,
  prices, tools, thresholds) over vague generalities. This is the deep-read page.
- Organize into 4-8 logical sections (fundamentals, step-by-step, common
  mistakes, advanced/edge cases, etc.).
- ONLY use facts found in the transcripts. Never invent. If unsure, omit.
- If creators contradict each other, present both positions and attribute them.
- Plain, direct, readable. No hype, no filler, no "in this video".
"""


# A (Channel, Mon YYYY) citation parenthetical — used to dedupe repeats.
_CITE_RE = re.compile(r"\s*\([^()]*,\s*[A-Za-z]{3,9}\.?\s+(?:19|20)\d{2}\)")
PARA_CHAR_LIMIT = 600   # split paragraphs longer than this so nothing is a wall


def _dedupe_citations(text):
    """Drop IDENTICAL citations repeated within one paragraph (keep the first).

    Stops 'the same video cited 3 times for the same point'. Distinct sources in
    a paragraph are left alone.
    """
    seen = set()

    def repl(m):
        key = re.sub(r"\s+", " ", m.group(0).strip())
        if key in seen:
            return ""
        seen.add(key)
        return m.group(0)

    return re.sub(r"\s{2,}", " ", _CITE_RE.sub(repl, text)).strip()


def _split_long(para, limit=PARA_CHAR_LIMIT):
    """Break an over-long paragraph into shorter ones at sentence boundaries."""
    if len(para) <= limit:
        return [para]
    sents = re.split(r"(?<=[.!?])\s+", para)
    chunks, cur = [], ""
    for s in sents:
        if cur and len(cur) + len(s) + 1 > limit:
            chunks.append(cur.strip())
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        chunks.append(cur.strip())
    return chunks


def _clean_paragraphs(body):
    """Split body into paragraphs, dedupe per-paragraph citations, break walls,
    and merge any stray citation-only / tiny fragment into the prior paragraph."""
    out = []
    for p in re.split(r"\n\s*\n", body):
        p = _dedupe_citations(p.strip())
        if not p:
            continue
        for chunk in _split_long(p):
            stripped = _CITE_RE.sub("", chunk).strip()   # text minus citations
            if out and len(stripped) < 15:               # basically just a cite
                out[-1] = f"{out[-1]} {chunk}".strip()
            else:
                out.append(chunk)
    return out


def section_anchor(heading):
    """Telegraph builds a heading's anchor id by replacing spaces with hyphens
    (punctuation/case preserved). A same-page jump link is '#' + that. Verified
    against live telegra.ph HTML."""
    return "#" + heading.strip().replace(" ", "-")


def _video_id(doc_id):
    return doc_id.split("youtube:", 1)[-1] if doc_id else doc_id


def _transcript_text(video_id):
    """Load a saved transcript's plain text, or '' if missing."""
    f = TRANSCRIPT_DIR / f"{video_id}.json"
    if not f.exists():
        return ""
    try:
        tr = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return ""
    text = tr.get("text") or " ".join(s.get("text", "") for s in tr.get("segments", []))
    return text.strip()


def build_topic_chapter(conn, topic):
    """Generate a long-form, transcript-grounded chapter for a topic.

    Returns the same renderer-agnostic shape as build_topic_data, except each
    section carries `paragraphs` (prose) instead of `points` (bullets):
      {topic, n_videos, span, updated, intro,
       sections: [{heading, paragraphs: [str, ...]}], sources: [...]}
    Returns None if the topic has no usable transcripts.
    """
    insights = kb.insights_for_topic(conn, topic)
    if not insights:
        return None
    videos = kb.videos_for_topic(conn, topic)

    blocks, used = [], 0
    for v in videos:
        text = _transcript_text(_video_id(v["doc_id"]))
        if not text:
            continue
        if len(text) > PER_VIDEO_CHAR_CAP:
            text = text[:PER_VIDEO_CHAR_CAP] + " […transcript trimmed…]"
        if used + len(text) > CORPUS_CHAR_CAP:
            break
        used += len(text)
        date = fmt_date(v["published"]) or "date unknown"
        blocks.append(f'### {v["channel"]} — "{v["title"]}" ({date})\n{text}')
    if not blocks:
        return None

    raw = synth.write(
        CHAPTER_PROMPT.format(topic=topic, n=len(blocks), corpus="\n\n".join(blocks)),
        max_tokens=CHAPTER_MAX_TOKENS, system=CHAPTER_SYSTEM,
    )
    data = _extract_json(raw)
    now = datetime.now(timezone.utc)

    sections = []
    for sec in data.get("sections", []):
        heading = str(sec.get("heading", "")).strip()
        paragraphs = _clean_paragraphs(str(sec.get("body", "")))
        if not paragraphs:
            continue
        key_points = []
        for kp in sec.get("key_points", []):
            text = str(kp.get("text", "")).strip()
            if text:
                key_points.append({"lead": str(kp.get("lead", "")).strip(), "text": text})
        sections.append({"heading": heading, "anchor": section_anchor(heading),
                         "key_points": key_points, "paragraphs": paragraphs})
    if not sections:
        return None

    return {
        "topic": topic,
        "intro": _dedupe_citations(str(data.get("intro", ""))),
        "n_insights": len(insights),
        "n_videos": len(blocks),
        "updated": f"{now:%Y-%m-%d}",
        "span": date_span(insights),
        "sections": sections,
        "sources": _sources_list(insights),
    }


def render_chapter_markdown(data):
    """Render a chapter-data dict (sections with paragraphs) to Markdown."""
    out = [f"# {data['topic']}", ""]
    if data["intro"]:
        out += ["> " + data["intro"], ""]
    meta = f"{data['n_videos']} videos"
    if data["span"]:
        meta += f" · sources {data['span']}"
    meta += f" · updated {data['updated']}"
    out += [f"_{meta}_", ""]
    cite_map = build_cite_map(data.get("sources"))

    # Skim layer: key points up top, each linking down to its full section.
    skim = [(kp, sec) for sec in data["sections"] for kp in sec.get("key_points", [])]
    if skim:
        out += ["## Key Points", ""]
        for kp, sec in skim:
            lead = f"**[{kp['lead']}]({sec['anchor']})** — " if kp["lead"] else ""
            out.append(f"- {lead}{kp['text']}")
        out.append("")

    for sec in data["sections"]:
        if sec["heading"]:
            out += [f"## {sec['heading']}", ""]
        for para in sec["paragraphs"]:
            out += [inline_to_markdown(para, cite_map), ""]
    if data.get("sources"):
        out += ["## Sources", ""]
        for i, s in enumerate(data["sources"], 1):
            title = f'"{s["title"]}"'
            link = f"[{title}]({s['url']})" if s["url"] else title
            date = f" ({s['date']})" if s["date"] else ""
            out.append(f"{i}. {s['channel']} — {link}{date}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def render_markdown(data):
    """Render a topic-data dict to a Markdown page string."""
    out = [f"# {data['topic']}", ""]
    if data["intro"]:
        out += ["> " + data["intro"], ""]
    meta = f"{data['n_insights']} insights · {data['n_videos']} videos"
    if data["span"]:
        meta += f" · sources {data['span']}"
    meta += f" · updated {data['updated']}"
    out += [f"_{meta}_", ""]
    for sec in data["sections"]:
        if sec["heading"]:
            out += [f"## {sec['heading']}", ""]
        for pt in sec["points"]:
            cites = ", ".join(_citation(c) for c in pt["cites"])
            cite_str = f" ({cites})" if cites else ""
            lead = f"**{pt['lead']}** — " if pt["lead"] else ""
            out.append(f"- {lead}{pt['text']}{cite_str}")
        out.append("")
    if data.get("sources"):
        out += ["## Sources", ""]
        for i, s in enumerate(data["sources"], 1):
            title = f'"{s["title"]}"'
            link = f"[{title}]({s['url']})" if s["url"] else title
            date = f" ({s['date']})" if s["date"] else ""
            out.append(f"{i}. {s['channel']} — {link}{date}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def build_topic_page(conn, topic):
    """Return (markdown, n_videos) for a topic's long-form chapter, or (None, 0)."""
    data = build_topic_chapter(conn, topic)
    if not data:
        return None, 0
    return render_chapter_markdown(data), data["n_videos"]


def generate_all(only_topics=None):
    """Regenerate topic markdown pages that have insights, plus an index. If
    only_topics is given, regenerate just those (others keep their existing .md).
    Returns the list of (topic, n_videos) written this call."""
    WIKI_DIR.mkdir(parents=True, exist_ok=True)
    written = []
    with kb.connect() as conn:
        counts = kb.topic_counts(conn)
        for topic in topics.topic_names():          # stable display order
            if topic not in counts:
                continue
            if only_topics is not None and topic not in only_topics:
                continue
            try:
                md, n = build_topic_page(conn, topic)
            except Exception as e:
                print(f"  SKIP {topic}: {type(e).__name__}: {e}")
                continue
            if not md:
                continue
            (WIKI_DIR / f"{_slug(topic)}.md").write_text(md, encoding="utf-8")
            written.append((topic, n))
            print(f"  wrote wiki/{_slug(topic)}.md ({n} insights)")
        st = kb.stats(conn)

    now = datetime.now(timezone.utc)
    idx = ["# OFM Knowledge Wiki", "",
           f"_{st['documents']} sources · {st['insights']} insights · "
           f"updated {now:%Y-%m-%d}_", "", "## Topics", ""]
    for topic, n in written:
        idx.append(f"- [{topic}]({_slug(topic)}.md) — {n} insights")
    (WIKI_DIR / "index.md").write_text("\n".join(idx) + "\n", encoding="utf-8")
    return written


if __name__ == "__main__":
    written = generate_all()
    print(f"\nGenerated {len(written)} topic page(s) in {WIKI_DIR}")
