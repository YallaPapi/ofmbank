"""Telegraph wiki surface — publish the KB as real, cited article pages.

Each topic becomes a Telegraph page (telegra.ph): unlimited length, headings,
timestamped source links, and links between pages — the closest thing to a real
wiki, and it opens natively inside Telegram (and as a plain web URL). An index
page links them all together.

Pages are EDITED in place on every run, so each topic's URL is stable — we pin
that URL once in the matching Telegram forum topic and it auto-updates forever.

State (gitignored):
  telegraph_account.json   {access_token, ...}      the publishing account
  telegraph_pages.json     {topic: {path,url,pinned_msg_id}}  stable page refs

Telegraph API verified against https://telegra.ph/api (createAccount / createPage
/ editPage; content = JSON-encoded array of Node objects; tags h3,h4,p,ul,li,a,…).
"""

import asyncio
import json
import sys
from pathlib import Path

import httpx

import kb
import topics
import wiki
import yt_common

BASE = Path(__file__).resolve().parent
ACCOUNT_FILE = BASE / "telegraph_account.json"
PAGES_FILE = BASE / "telegraph_pages.json"
API = "https://api.telegra.ph"

SHORT_NAME = "OFM Wiki"
AUTHOR_NAME = "OFM Knowledge Wiki"
INDEX_TITLE = "OFM Knowledge Wiki"


# ---------------------------------------------------------------- account/state
def _load_json(path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def _save_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _api(method, **params):
    """Call a Telegraph method; return result dict. Raises on API error."""
    resp = httpx.post(f"{API}/{method}", data=params, timeout=60)
    resp.raise_for_status()
    body = resp.json()
    if not body.get("ok"):
        raise RuntimeError(f"Telegraph {method} failed: {body.get('error')}")
    return body["result"]


def get_account():
    """Load the cached account or create one once, persisting the access token."""
    acct = _load_json(ACCOUNT_FILE, None)
    if acct and acct.get("access_token"):
        return acct
    acct = _api("createAccount", short_name=SHORT_NAME, author_name=AUTHOR_NAME)
    _save_json(ACCOUNT_FILE, acct)
    print(f"Created Telegraph account '{SHORT_NAME}'.")
    return acct


# ---------------------------------------------------------------- node builders
def _ts(seconds):
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


def _cite_nodes(cites):
    """Render citations as ' (Jun 2026, Mar 2026)' — date label, link jumps to the
    exact moment. Falls back to a timestamp when a source has no known date."""
    if not cites:
        return []
    nodes = [{"tag": "i", "children": [" ("]}]
    inner = []
    for i, c in enumerate(cites):
        if i:
            inner.append(", ")
        label = wiki.cite_label(c)
        url = c.get("source_url") or c.get("doc_url") or ""
        inner.append({"tag": "a", "attrs": {"href": url}, "children": [label]}
                     if url else label)
    inner.append(")")
    nodes.append({"tag": "i", "children": inner})
    return nodes


def topic_nodes(data, index_url=None):
    """Build the Telegraph content (node array) for one topic-data dict.

    Visual structure for readability: blockquote intro, an italic meta line, then
    per section an <hr> divider + <h3> heading, and each point as its OWN spaced
    paragraph led by a bold anchor — so the page reads like an article, not a wall.
    """
    cite_map = wiki.build_cite_map(data.get("sources"))
    nodes = []
    if data["intro"]:
        nodes.append({"tag": "blockquote",
                      "children": wiki.inline_to_nodes(data["intro"], cite_map)})
    meta = f"{data['n_videos']} videos"
    if data.get("span"):
        meta += f" · sources {data['span']}"
    meta += f" · updated {data['updated']}"
    nodes.append({"tag": "p", "children": [{"tag": "i", "children": [meta]}]})

    # Skim layer: key points up top; tapping a point jumps to its section below
    # (same-page anchor link). Verified that fragment hrefs survive on Telegraph.
    skim = [(kp, sec) for sec in data["sections"] for kp in sec.get("key_points", [])]
    if skim:
        nodes.append({"tag": "hr"})
        nodes.append({"tag": "h3", "children": ["Key Points"]})
        items = []
        for kp, sec in skim:
            children = []
            if kp["lead"]:
                children.append({"tag": "a", "attrs": {"href": sec["anchor"]},
                                 "children": [{"tag": "b", "children": [kp["lead"]]}]})
                children.append(" — ")
            children.append(kp["text"])
            items.append({"tag": "li", "children": children})
        nodes.append({"tag": "ul", "children": items})

    for sec in data["sections"]:
        nodes.append({"tag": "hr"})
        if sec["heading"]:
            nodes.append({"tag": "h3", "children": [sec["heading"]]})
        # Long-form chapter: one <p> per prose paragraph, with inline **bold**,
        # *italic*, and (Channel, date) citations rendered as links to the video.
        for para in sec.get("paragraphs", []):
            nodes.append({"tag": "p", "children": wiki.inline_to_nodes(para, cite_map)})
        for pt in sec.get("points", []):
            children = []
            if pt.get("lead"):
                children.append({"tag": "b", "children": [pt["lead"]]})
                children.append(" — ")
            children.append(pt["text"])
            children += _cite_nodes(pt["cites"])
            nodes.append({"tag": "p", "children": children})

    # Sources — the full list of videos behind the page (who + title + date), so
    # the long titles live here once instead of cluttering every point.
    if data.get("sources"):
        nodes.append({"tag": "hr"})
        nodes.append({"tag": "h3", "children": ["Sources"]})
        items = []
        for s in data["sources"]:
            title_node = ({"tag": "a", "attrs": {"href": s["url"]}, "children": [s["title"]]}
                          if s["url"] else s["title"])
            date = f" ({s['date']})" if s["date"] else ""
            items.append({"tag": "li", "children": [f"{s['channel']} — ", title_node, date]})
        nodes.append({"tag": "ol", "children": items})

    nodes.append({"tag": "hr"})
    foot = ["Part of the OFM Knowledge Wiki"]
    if index_url:
        foot = ["Part of the ",
                {"tag": "a", "attrs": {"href": index_url}, "children": ["OFM Knowledge Wiki"]},
                " — all topics"]
    nodes.append({"tag": "p", "children": [{"tag": "i", "children": foot}]})
    return nodes


def index_nodes(pages, stats):
    """Build the index page linking to every topic page (in display order)."""
    nodes = [{"tag": "p", "children": [
        {"tag": "i", "children": [
            f"{stats['documents']} sources · {stats['insights']} insights "
            f"across {len(pages)} topics"]}]},
        {"tag": "p", "children": [
            "An automatically-built, fully-cited knowledge base of OnlyFans-"
            "management know-how, distilled from YouTube. Every point links to "
            "the exact moment in the source video."]},
        {"tag": "h3", "children": ["Topics"]}]
    items = []
    for topic in topics.topic_names():
        if topic in pages:
            items.append({"tag": "li", "children": [
                {"tag": "a", "attrs": {"href": pages[topic]["url"]},
                 "children": [topic]}]})
    nodes.append({"tag": "ul", "children": items})
    return nodes


# ---------------------------------------------------------------- publishing
def _create_or_edit(token, state_entry, title, nodes):
    """Edit the page if we have its path, else create. Returns {path,url}."""
    content = json.dumps(nodes, ensure_ascii=False)
    if state_entry and state_entry.get("path"):
        r = _api("editPage", access_token=token, path=state_entry["path"],
                 title=title, content=content, author_name=AUTHOR_NAME)
    else:
        r = _api("createPage", access_token=token, title=title,
                 content=content, author_name=AUTHOR_NAME)
    return {"path": r["path"], "url": r["url"]}


def publish_pages(only_topics=None):
    """Create/refresh the Telegraph index + topic pages. Returns the pages state
    dict {topic: {path,url,(pinned_msg_id)}}. No Telegram involved.

    only_topics: if given (a set of topic names), regenerate just those chapters
    (the expensive transcript->prose calls) and leave the rest untouched — used by
    the daily run so we only rewrite topics that actually got new videos. The
    index is always refreshed (cheap) so new pages get linked.
    """
    token = get_account()["access_token"]
    pages = _load_json(PAGES_FILE, {})

    # Ensure an index page exists first so topic footers can link to it.
    if "__index__" not in pages:
        ph = _create_or_edit(token, None, INDEX_TITLE,
                             [{"tag": "p", "children": ["Building…"]}])
        pages["__index__"] = ph
        _save_json(PAGES_FILE, pages)
    index_url = pages["__index__"]["url"]

    with kb.connect() as conn:
        for topic in topics.topic_names():
            if only_topics is not None and topic not in only_topics:
                continue
            try:
                data = wiki.build_topic_chapter(conn, topic)
                if not data:
                    continue
                ref = _create_or_edit(token, pages.get(topic), topic,
                                      topic_nodes(data, index_url))
            except Exception as e:
                print(f"  SKIP {topic}: {type(e).__name__}: {e}")
                continue
            pages.setdefault(topic, {}).update(ref)
            print(f"  {topic}: {ref['url']}")
            _save_json(PAGES_FILE, pages)
        st = kb.stats(conn)

    topic_pages = {t: p for t, p in pages.items() if t != "__index__"}
    ref = _create_or_edit(token, pages["__index__"], INDEX_TITLE,
                          index_nodes(topic_pages, st))
    pages["__index__"].update(ref)
    _save_json(PAGES_FILE, pages)
    print(f"  index: {ref['url']}")
    return pages


# ---------------------------------------------------------------- telegram pins
async def pin_links(pages):
    """Post + pin a 'read the wiki' link in each topic thread, once per topic.

    Idempotent: a topic with a stored pinned_msg_id is skipped (its page URL is
    stable and auto-updates, so the existing pin stays correct).
    """
    async with yt_common.make_client() as client:
        channel = await yt_common.get_or_create_forum(client)
        topic_map = await yt_common.ensure_topics(client, channel)

        # Pin the index in the General topic (id 1) if not already.
        idx = pages.get("__index__", {})
        if idx.get("url") and not idx.get("pinned_msg_id"):
            msg = await client.send_message(
                channel, f"📚 **OFM Knowledge Wiki — all topics**\n{idx['url']}",
                reply_to=1, link_preview=True)
            await client.pin_message(channel, msg, notify=False)
            idx["pinned_msg_id"] = msg.id
            _save_json(PAGES_FILE, pages)
            print("  pinned index in General")

        for topic, ref in pages.items():
            if topic == "__index__" or ref.get("pinned_msg_id"):
                continue
            tid = topic_map.get(topic)
            if not tid:
                continue
            msg = await client.send_message(
                channel, f"📖 **{topic} — full wiki**\nLiving, cited summary of "
                f"everything on {topic}. Tap to read:\n{ref['url']}",
                reply_to=tid, link_preview=True)
            await client.pin_message(channel, msg, notify=False)
            ref["pinned_msg_id"] = msg.id
            _save_json(PAGES_FILE, pages)
            print(f"  pinned '{topic}' wiki link")


def main():
    pages = publish_pages()
    if "--no-pin" not in sys.argv:
        asyncio.run(pin_links(pages))
    print("Done.")


if __name__ == "__main__":
    main()
