"""Text synthesis backend — Claude (default) or Grok.

Selected by SUMMARIZER in .env ("claude" | "grok"; default claude). Both expose
the same `write(prompt, max_tokens, system) -> str` so summarize.py doesn't care
which one is wired in. Claude needs ANTHROPIC_API_KEY; Grok needs GROK_API_KEY.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
# override=True so the project's .env wins over any ANTHROPIC_API_KEY already in
# the shell environment (e.g. Claude Code's own key), which would otherwise shadow it.
load_dotenv(BASE / ".env", override=True)

BACKEND = os.environ.get("SUMMARIZER", "claude").strip().lower()

CLAUDE_MODEL = "claude-sonnet-4-6"
GROK_URL = "https://api.x.ai/v1/chat/completions"
GROK_MODEL = "grok-4.3"


def _write_claude(prompt, max_tokens, system):
    from anthropic import Anthropic
    client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    kwargs = {
        "model": CLAUDE_MODEL,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    if system:
        kwargs["system"] = system
    resp = client.messages.create(**kwargs)
    return resp.content[0].text.strip()


def _write_grok(prompt, max_tokens, system):
    import httpx
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    payload = {"model": GROK_MODEL, "messages": messages, "max_tokens": max_tokens}
    headers = {
        "Authorization": f"Bearer {os.environ['GROK_API_KEY']}",
        "Content-Type": "application/json",
    }
    resp = httpx.post(GROK_URL, json=payload, headers=headers, timeout=180)
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"].strip()


def write(prompt, max_tokens=1500, system=None):
    """Write text with the configured backend and return it."""
    if BACKEND == "grok":
        return _write_grok(prompt, max_tokens, system)
    return _write_claude(prompt, max_tokens, system)


if __name__ == "__main__":
    print(f"backend = {BACKEND}")
    print(write("Reply with exactly: OK", max_tokens=20))
