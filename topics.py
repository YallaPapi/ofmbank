"""The fixed topic taxonomy for the OFM video feed.

Each video is classified into exactly ONE of these by the summarizer. The set is
deliberately broad so the feed doesn't fragment into a hundred sub-threads — keep
it that way. To add/remove a bucket, edit TOPICS below (name -> one-line
description the classifier reads). The order here is the order topics are created
in the Telegram forum.

`OTHER_TOPIC` is the catch-all the classifier must use when nothing else fits, so
the model is never forced to mislabel a video.
"""

OTHER_TOPIC = "Other"

TOPICS = {
    "Reddit": "Reddit marketing, subreddits, posting strategy, karma, verification, bans.",
    "Instagram": "Instagram growth, reels, stories, IG funnels, shadowbans, account warming.",
    "TikTok": "TikTok growth, viral clips, the TikTok algorithm, account creation/warming.",
    "Twitter/X": "Twitter / X marketing, posting, growth, communities, and funnels.",
    "Sales & Chatting": "Chatting, sexting scripts, PPV/pricing, upsells, whales, fan monetization, sales psychology.",
    "Recruiting & Team": "Hiring and managing chatters/VAs, training, SOPs, pay structures, team management.",
    "AI & Tools": "AI tools, automation, software, bots, and tech used to run the operation.",
    "Agency & Business": "Running/scaling an OFM agency, models acquisition, finance, legal, mindset, general business.",
    OTHER_TOPIC: "Anything that does not clearly fit one of the other topics.",
}


def topic_names():
    """Topic names in display order."""
    return list(TOPICS.keys())


def classifier_menu():
    """The topic list rendered for the LLM prompt: 'Name — description' lines."""
    return "\n".join(f"- {name}: {desc}" for name, desc in TOPICS.items())


def normalize(name):
    """Map an LLM-returned topic string to a valid topic, else OTHER_TOPIC.

    Case-insensitive exact match first, then a loose contains match (so 'Twitter'
    resolves to 'Twitter/X'). Anything unrecognized falls back to Other.
    """
    if not name:
        return OTHER_TOPIC
    name = name.strip()
    for t in TOPICS:
        if t.lower() == name.lower():
            return t
    for t in TOPICS:
        if t.lower() in name.lower() or name.lower() in t.lower():
            return t
    return OTHER_TOPIC
