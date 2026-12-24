"""Small durable index of public feed pointers. No credentials or article bodies."""
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

STATE_FILE = Path("scout_pending.json")
GAME = re.compile(r"\b(?:gta\s*(?:vi|6)|grand theft auto (?:vi|6)|гта\s*6)\b", re.I)


def key(url):
    p = urlsplit(url)
    # A pointer, never a request target. Strip only fragments and known marketing tags.
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        raise ValueError("Invalid public feed URL")
    params = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
              if not k.lower().startswith("utm_")]
    return hashlib.sha256(urlunsplit((p.scheme, p.netloc.lower(), p.path,
                                      urlencode(params), "")).encode()).hexdigest()


def read_state():
    if not STATE_FILE.exists():
        return {"version": 1, "turn": 0, "pending": {}, "delivered": {}}
    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    if (state.get("version") != 1 or not isinstance(state.get("pending"), dict)
            or not isinstance(state.get("delivered"), dict)
            or type(state.get("turn")) is not int):
        raise ValueError("Refusing to overwrite unreadable scout_pending.json")
    return state


def checkpoint(state):
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")) + "\n",
                   encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def ingest(state, posts, keywords, guide_candidate, seen_ids):
    """Deduplicate by URL. Retain public references until a terminal disposition.
    A full feed document is used in memory only. If it disappears before a verdict,
    its reference stays in pending; an ordinary vague title is not a negative verdict.
    """
    live, done = {}, []
    for p in posts:
        try:
            k = key(p["link"])
        except (ValueError, TypeError):
            continue  # never serialize malformed/credential-bearing pointers

        if k in state["delivered"]:
            done.append(p["id"])
            continue
        row = state["pending"].get(k)
        if not row:
            if p["id"] in seen_ids:
                continue
            if (not p["guide_host"] and not any(w in (p["title"] + " " + p["text"]).lower()
                                               for w in keywords)):
                done.append(p["id"])
                continue
            if p["guide_host"] and not guide_candidate(p):
                done.append(p["id"])
                continue
            row = state["pending"][k] = {
                "ids": [], "title": p["title"], "link": p["link"],
                "source": p["istochnik"], "guide_host": p["guide_host"],
                "yt_handle": p.get("yt_handle"), "yt_id": p.get("yt_id"),
                "published": p["published"].isoformat() if p["published"] else None,
                "first": state["turn"], "tries": 0, "after": 0,
            }
        # A known channel's own feed may arrive through a second source after a
        # generic pointer. Preserve the actual trusted metadata, never infer it.
        if p.get("yt_handle") and p.get("yt_id") and not row.get("yt_id"):
            row.update(yt_handle=p["yt_handle"], yt_id=p["yt_id"], title=p["title"],
                       link=p["link"], source=p["istochnik"],
                       published=p["published"].isoformat() if p["published"] else None)
        if p["id"] not in row["ids"]:
            row["ids"].append(p["id"])
        # Keep the more informative rendition when two feeds carry the same URL.
        if k not in live or len(p["text"]) > len(live[k]["text"]):
            live[k] = p
    return live, done


def replay_guide(row):
    return dict(title=row["title"], text="", image_url="", link=row["link"],
                guide_host=row["guide_host"], istochnik=row["source"],
                yt_handle=row.get("yt_handle"), yt_id=row.get("yt_id"),
                published=datetime.fromisoformat(row["published"]) if row["published"] else None)


def candidates(state, live):
    """Strong GTA VI titles first, interleaved with oldest pointers to avoid starvation."""
    eligible = [k for k, r in state["pending"].items() if not r.get("ready") and not r["guide_host"] and k in live
                and r["after"] <= state["turn"]]
    eligible.sort(key=lambda k: (state["pending"][k]["first"], k))
    strong = [k for k in eligible if GAME.search(live[k]["title"])]
    seen = set()
    for i, k in enumerate(eligible):
        for x in ([strong[i], k] if i < len(strong) else [k]):
            if x not in seen:
                seen.add(x)
                yield x
