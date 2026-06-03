"""Knowledge store — the durable substrate behind the wiki.

A single SQLite file (data/kb.db, stdlib sqlite3, no extra deps) holding:

  documents  one row per ingested source (a YouTube video for now; the schema is
             source-agnostic so Telegram / PDFs / articles slot in later).
  insights   atomic, topic-tagged, CITED knowledge units extracted from a
             document. Each carries a timestamped source_url so the wiki always
             links back to the exact moment.

Re-extracting a document replaces its insights (delete-by-doc then insert), so
the store is idempotent and safe to re-run.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / "data" / "kb.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id      TEXT PRIMARY KEY,   -- e.g. "youtube:VIDEOID"
    source_type TEXT NOT NULL,      -- "youtube" | "telegram" | "pdf" | ...
    title       TEXT,
    url         TEXT,
    channel     TEXT,
    published   TEXT,               -- source publish date (YYYYMMDD or ISO)
    duration    REAL,
    ingested_at TEXT
);

CREATE TABLE IF NOT EXISTS insights (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id      TEXT NOT NULL REFERENCES documents(doc_id),
    topic       TEXT NOT NULL,
    claim       TEXT NOT NULL,      -- the insight, one self-contained sentence
    detail      TEXT,              -- optional specifics (numbers, names, how-to)
    t           INTEGER,           -- timestamp into the source, seconds (nullable)
    source_url  TEXT,              -- deep link (watch?v=..&t=Ns) back to the spot
    created_at  TEXT
);

CREATE INDEX IF NOT EXISTS idx_insights_topic ON insights(topic);
CREATE INDEX IF NOT EXISTS idx_insights_doc   ON insights(doc_id);
"""


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    # WAL + a busy timeout so a reader (e.g. the wiki publisher) and the writer
    # (the pipeline) can run at the same time without "database is locked".
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.executescript(SCHEMA)
    return conn


def _now():
    return datetime.now(timezone.utc).isoformat()


def upsert_document(conn, doc_id, source_type, title=None, url=None,
                    channel=None, published=None, duration=None):
    conn.execute(
        """INSERT INTO documents
             (doc_id, source_type, title, url, channel, published, duration, ingested_at)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(doc_id) DO UPDATE SET
             source_type=excluded.source_type, title=excluded.title,
             url=excluded.url, channel=excluded.channel,
             published=excluded.published, duration=excluded.duration,
             ingested_at=excluded.ingested_at""",
        (doc_id, source_type, title, url, channel, published, duration, _now()),
    )
    conn.commit()


def replace_insights(conn, doc_id, insights):
    """Replace all insights for a document. `insights` = list of dicts with keys
    topic, claim, detail, t, source_url."""
    conn.execute("DELETE FROM insights WHERE doc_id = ?", (doc_id,))
    conn.executemany(
        """INSERT INTO insights (doc_id, topic, claim, detail, t, source_url, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        [(doc_id, i["topic"], i["claim"], i.get("detail"), i.get("t"),
          i.get("source_url"), _now()) for i in insights],
    )
    conn.commit()


def has_document(conn, doc_id):
    row = conn.execute("SELECT 1 FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    return row is not None


def insights_for_topic(conn, topic):
    """All insights for a topic, joined with their document for citation context.
    Newest documents first, then by timestamp within a document."""
    rows = conn.execute(
        """SELECT i.claim, i.detail, i.t, i.source_url,
                  d.title AS doc_title, d.channel AS doc_channel,
                  d.published AS doc_published, d.url AS doc_url
             FROM insights i JOIN documents d ON d.doc_id = i.doc_id
            WHERE i.topic = ?
            ORDER BY d.ingested_at DESC, i.t ASC""",
        (topic,),
    ).fetchall()
    return [dict(r) for r in rows]


def videos_for_topic(conn, topic):
    """Distinct videos that contributed insights to a topic, newest first.
    Returns dicts with doc_id, title, channel, published, url — used to pull the
    full transcripts when writing the long-form chapter for that topic."""
    rows = conn.execute(
        """SELECT DISTINCT d.doc_id, d.title, d.channel, d.published, d.url
             FROM insights i JOIN documents d ON d.doc_id = i.doc_id
            WHERE i.topic = ?
            ORDER BY d.published DESC""",
        (topic,),
    ).fetchall()
    return [dict(r) for r in rows]


def topic_counts(conn):
    """{topic: insight_count} for topics that have any insights."""
    rows = conn.execute(
        "SELECT topic, COUNT(*) AS n FROM insights GROUP BY topic ORDER BY n DESC"
    ).fetchall()
    return {r["topic"]: r["n"] for r in rows}


def stats(conn):
    d = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    i = conn.execute("SELECT COUNT(*) FROM insights").fetchone()[0]
    return {"documents": d, "insights": i, "by_topic": topic_counts(conn)}


if __name__ == "__main__":
    with connect() as conn:
        print(stats(conn))
