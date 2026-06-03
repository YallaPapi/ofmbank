"""Telegram layer — client, the forum supergroup, its topics, and posting.

The feed is ONE Telegram forum supergroup; each topic in topics.py becomes a
Topic thread (the "subgroups"). A video summary is posted into the thread for its
classified topic.

State (gitignored):
  ofm_videos_channel.txt   the supergroup's peer id (created once, reused)
  ofm_videos_topics.json   {topic_name: topic_id} so we post into the right thread

Telethon API verified against 1.43.2:
  channels.CreateChannelRequest(megagroup=True, forum=True)   create forum group
  messages.CreateForumTopicRequest(peer, title, ...)          create a topic
  messages.GetForumTopicsRequest(peer, ...)                   list existing topics
  send_message(peer, text, reply_to=topic_id)                 post into a topic
"""

import asyncio
import json
import os
import random
import sys
from pathlib import Path

# Force UTF-8 stdout/stderr so emoji in titles/text never crash a Windows console.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

from dotenv import load_dotenv
from telethon import TelegramClient, utils
from telethon.errors import FloodWaitError
from telethon.tl.functions.channels import CreateChannelRequest
from telethon.tl.functions.messages import CreateForumTopicRequest, GetForumTopicsRequest

import topics as topic_cfg

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")

API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
SESSION = str(BASE / "session")

CHANNEL_CACHE = BASE / "ofm_videos_channel.txt"
TOPICS_CACHE = BASE / "ofm_videos_topics.json"
CHANNEL_TITLE = "🎬 OFM Video Digest"
CHANNEL_ABOUT = "Auto-summaries of OFM YouTube videos, sorted by topic."

TG_LIMIT = 4096


def make_client():
    return TelegramClient(SESSION, API_ID, API_HASH)


async def get_or_create_forum(client):
    """Return the forum supergroup, creating it once and caching its peer id."""
    if CHANNEL_CACHE.exists():
        try:
            peer_id = int(CHANNEL_CACHE.read_text(encoding="utf-8").strip())
            return await client.get_entity(peer_id)
        except Exception as e:
            print(f"Stored forum unresolvable ({e}); recreating.")

    result = await client(CreateChannelRequest(
        title=CHANNEL_TITLE, about=CHANNEL_ABOUT, megagroup=True, forum=True,
    ))
    channel = result.chats[0]
    peer_id = utils.get_peer_id(channel)
    CHANNEL_CACHE.write_text(str(peer_id), encoding="utf-8")
    print(f"Created forum supergroup '{CHANNEL_TITLE}' (id {peer_id}).")
    return channel


def _load_topic_map():
    if TOPICS_CACHE.exists():
        try:
            return json.loads(TOPICS_CACHE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_topic_map(m):
    TOPICS_CACHE.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")


def _new_topic_id(result):
    """Extract the created topic's id from a CreateForumTopic Updates result.

    The topic id is the id of the service message that creates it. We take the
    largest new channel-message id in the update set.
    """
    ids = []
    for u in getattr(result, "updates", []):
        msg = getattr(u, "message", None)
        if msg is not None and getattr(msg, "id", None):
            ids.append(msg.id)
    if not ids:
        raise RuntimeError("Could not determine new topic id from CreateForumTopic result.")
    return max(ids)


async def ensure_topics(client, channel):
    """Make sure every topic in topics.py exists in the forum; return name->id.

    Syncs against the forum's actual topics first (so we adopt any created by
    hand or in a prior run), then creates whatever's still missing. Result is
    cached to TOPICS_CACHE.
    """
    name_to_id = _load_topic_map()

    # Adopt existing topics from the server, matched by title.
    try:
        existing = await client(GetForumTopicsRequest(
            peer=channel, offset_date=0, offset_id=0, offset_topic=0, limit=100,
        ))
        by_title = {t.title: t.id for t in existing.topics if hasattr(t, "title")}
    except Exception as e:
        print(f"GetForumTopics failed ({e}); relying on cache only.")
        by_title = {}

    changed = False
    for name in topic_cfg.topic_names():
        if name in name_to_id:
            continue
        if name in by_title:
            name_to_id[name] = by_title[name]
            changed = True
            continue
        result = await client(CreateForumTopicRequest(
            peer=channel, title=name, random_id=random.randrange(1 << 62),
        ))
        name_to_id[name] = _new_topic_id(result)
        changed = True
        print(f"  created topic '{name}' (id {name_to_id[name]})")

    if changed:
        _save_topic_map(name_to_id)
    return name_to_id


def split_for_telegram(text, limit=TG_LIMIT):
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        yield text[:cut]
        text = text[cut:].lstrip("\n")
    if text:
        yield text


async def post_to_topic(client, channel, topic_id, text):
    """Post text (split if long) into a forum topic, retrying once on flood-wait.

    link_preview is on for the first chunk so the YouTube link shows a card.
    """
    chunks = list(split_for_telegram(text))
    for i, chunk in enumerate(chunks):
        try:
            await client.send_message(
                channel, chunk, reply_to=topic_id,
                link_preview=(i == 0),
            )
        except FloodWaitError as e:
            print(f"Flood-wait {e.seconds}s; sleeping then retrying.")
            await asyncio.sleep(e.seconds + 1)
            await client.send_message(channel, chunk, reply_to=topic_id,
                                      link_preview=(i == 0))


if __name__ == "__main__":
    # Self-test: create/find the forum + all topics, print the resolved map.
    async def _main():
        async with make_client() as client:
            ch = await get_or_create_forum(client)
            print(f"forum: {getattr(ch, 'title', ch)}  id={utils.get_peer_id(ch)}")
            m = await ensure_topics(client, ch)
            for name, tid in m.items():
                print(f"  {name}: {tid}")
    asyncio.run(_main())
