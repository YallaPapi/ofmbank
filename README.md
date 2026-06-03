# ofmbank — OFM YouTube → topic-sorted Telegram digest

Watches a list of YouTube channels, and for every new upload it **downloads the
audio, transcribes it locally with faster-whisper (GPU), summarizes it with an
LLM, and posts the summary into the matching topic** of a single Telegram forum
supergroup — with clickable links back to the video, including timestamped
"key moments" that jump to the exact second.

Same spirit as the `telsum` Telegram digest, applied to YouTube.

## Pipeline

```
channels.txt ─▶ fetch.py       yt-dlp lists newest uploads, downloads bestaudio for new ones
             ─▶ transcribe.py  faster-whisper (GPU, CPU fallback) → text + [mm:ss] segments
             ─▶ summarize.py   LLM → { topic, headline, summary, key_moments[] } (the feed post)
             ─▶ yt_common.py   post into the video's Topic thread in the forum supergroup
             ─▶ extract.py     LLM → cited, topic-tagged insights → kb.db (the knowledge layer)
             ─▶ wiki.py        per-topic insights → living Markdown wiki pages (wiki/*.md)
```

State lives in `data/`:
- `data/seen.jsonl` — videos already handled (never re-downloaded/re-posted)
- `data/transcripts/<id>.json`, `data/summaries/<id>.json` — the record
- audio in `data/videos/` is deleted after transcription (keep with `--keep-audio`)

## Output: one forum, topics = subgroups

The feed is **one Telegram forum supergroup** (`🎬 OFM Video Digest`). Each entry
in `topics.py` is a Topic thread (Reddit / Instagram / TikTok / Twitter-X / Sales
& Chatting / Recruiting & Team / AI & Tools / Agency & Business / Other). The LLM
classifies each video into exactly one — it can't invent new topics, so the feed
never fragments. The supergroup id and topic ids are cached in
`ofm_videos_channel.txt` / `ofm_videos_topics.json` and reused every run.

Edit the topic list any time in `topics.py`; new topics are created on the next run.

## Knowledge base & wiki

Beyond the per-video feed, every transcript is mined into **cited, atomic
insights** that accumulate into a growing OFM wiki:

- `extract.py` — pulls the durable insights from a transcript (tactics, tools,
  numbers, lessons), each tagged with a topic and a **timestamped source link**,
  and stores them in `data/kb.db` (SQLite, stdlib — no extra dependency).
- `wiki.py` — for each topic, an LLM organizes + dedupes its insights into a
  clean Markdown page (`wiki/<topic>.md` + `wiki/index.md`). The LLM writes the
  prose; **code renders the citation links**, so every link is guaranteed real
  (same split of duties as the feed's clickable handles).

The `wiki/*.md` files are the durable knowledge base — readable as-is, and ready
to feed a static site (MkDocs/Quartz) or a Telegram surface later. `pipeline.py`
runs extraction per video and regenerates the wiki at the end of each run, so the
KB self-updates. Inspect it any time:

```powershell
.\venv\Scripts\python.exe kb.py                      # store stats (docs, insights, by topic)
.\venv\Scripts\python.exe extract.py <transcript.json>   # extract one transcript into kb.db
.\venv\Scripts\python.exe wiki.py                    # regenerate all wiki pages from kb.db
```

### Telegram surface — Telegraph pages

`telegraph_wiki.py` publishes the KB as **Telegraph article pages** (telegra.ph):
one page per topic plus an index, with sections, timestamped source links, and
links between pages — a real click-around wiki that opens natively in Telegram
*and* works as a plain web URL. Pages are **edited in place** (stable URLs), and a
📖 link to each is **pinned once** in the matching forum topic, so it auto-updates
forever. `pipeline.py` runs this at the end of every run, so the wiki self-updates
daily. State: `telegraph_account.json` (access token), `telegraph_pages.json`
(per-topic page paths/URLs + pinned message ids).

```powershell
.\venv\Scripts\python.exe telegraph_wiki.py          # publish all pages + pin links
.\venv\Scripts\python.exe telegraph_wiki.py --no-pin # publish/refresh pages only (no Telegram)
```

Feed posts (one per video, short) and wiki pages (one per topic, synthesized
across all videos, deduped + cited) are **different**: the feed is "what's new,"
the wiki is "the reference." See the per-video vs per-topic split above.

## Config

`.env` (copy from `.env.example`):

```
TG_API_ID, TG_API_HASH     my.telegram.org
ANTHROPIC_API_KEY          console.anthropic.com   (summaries, default)
GROK_API_KEY               console.x.ai            (only if SUMMARIZER=grok)
SUMMARIZER                 claude | grok           (default claude)
WHISPER_MODEL              tiny|base|small|medium|large-v3   (default small)
WHISPER_DEVICE             auto|cuda|cpu           (default auto)
WHISPER_COMPUTE            override compute_type    (else float16 on gpu / int8 on cpu)
```

`channels.txt` — one channel per line (`@handle`, channel URL, or playlist URL).

## Running

```powershell
.\venv\Scripts\python.exe pipeline.py                # newest 5/channel, post new
.\venv\Scripts\python.exe pipeline.py --limit 10     # look deeper (first-run backfill)
.\venv\Scripts\python.exe pipeline.py --dry          # everything except posting
.\venv\Scripts\python.exe pipeline.py --keep-audio   # don't delete downloaded audio

# component self-tests
.\venv\Scripts\python.exe fetch.py                   # list newest uploads per channel
.\venv\Scripts\python.exe transcribe.py <audio>      # transcribe one file
.\venv\Scripts\python.exe summarize.py <transcript.json>
.\venv\Scripts\python.exe yt_common.py               # create/find forum + topics
```

First run processes the newest few uploads per channel (backfill) so the feed has
content; later runs only handle uploads not in `seen.jsonl`.

## Scheduling (Windows Task Scheduler)

Point a daily task at `run_daily.bat` (logs to `log.txt`):

```powershell
schtasks /Create /TN "OfmbankDaily" /TR "%CD%\run_daily.bat" /SC DAILY /ST 07:00
schtasks /Run /TN "OfmbankDaily"     # fire now to test
```

## Setup (already done on this machine)

```powershell
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env   # then fill in keys
# Telegram session was reused from telsum; otherwise log in once with Telethon.
```

### GPU notes
Verified on an RTX 5060 (Blackwell, sm_120): `ctranslate2` 4.7.2 + the pip
`nvidia-cublas-cu12` / `nvidia-cudnn-cu12` (CUDA 12.9) libs work. `transcribe.py`
prepends those DLL dirs to PATH on Windows (ctranslate2's CUDA deps are delay-
loaded and resolve via PATH, not `add_dll_directory`). On `WHISPER_DEVICE=auto` a
CUDA failure falls back to CPU automatically. ffmpeg + yt-dlp are on PATH; audio
is taken as native bestaudio and decoded by faster-whisper (PyAV) — no re-encode.

## Tuning
- **Topics**: `topics.py` (`TOPICS` map — names + one-line descriptions the
  classifier reads). Keep it broad.
- **Summary shape / voice**: `summarize.py` `PROMPT` / `SYSTEM`.
- **Accuracy vs speed**: `WHISPER_MODEL` (`small` is fast; `medium`/`large-v3`
  are more accurate, slower).
- **How many uploads checked per run**: `pipeline.py` `DEFAULT_LIMIT` or `--limit`.
