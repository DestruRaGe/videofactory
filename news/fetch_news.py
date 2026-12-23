#!/usr/bin/env python3
"""
News fetcher for the Struja channel.

Pulls AI + EV headlines from Serbian and international RSS feeds, keeps only
FRESH (default <= 72 h) and ON-TOPIC stories, drops stories already used in a
previous episode, ranks them, and writes JSON for the writer.

Why not Google News in Serbian? Tested 2026-12-19: Google News RSS for
hl=sr / sr-Latn returns ~0-5 items, mostly years old (the first "verified"
episode was about a 2017 article). Direct Serbian outlet feeds are fresh, so
we pull those and keyword-filter them. English Google News with `when:2d`
works well and is used as an international source.

Stdlib only. Usage:
    python3 fetch_news.py [--limit N] [--max-age-hours 72] [--out DIR]
"""
import argparse
import email.utils
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT = os.path.join(HERE, "stories")
USED_FILE = os.path.join(DEFAULT_OUT, "_used.json")

# --- Sources ---------------------------------------------------------------
# (tag, url, language, needs_keyword_filter)
# General Serbian news feeds carry everything, so they are keyword-filtered.
SERBIAN_FEEDS = [
    ("netokracija", "https://netokracija.rs/feed", "sr", True),
    ("startit", "https://startit.rs/feed/", "sr", True),
    ("n1", "https://n1info.rs/feed/", "sr", True),
    ("b92", "https://www.b92.net/rss/b92/info", "sr", True),
    ("danas", "https://www.danas.rs/feed/", "sr", True),
    ("nova", "https://www.nova.rs/feed/", "sr", True),
    ("blic", "https://www.blic.rs/rss/Vesti", "sr", True),
    ("rts", "https://www.rts.rs/page/stories/sr/rss.html", "sr", True),
]
INTL_FEEDS = [
    ("electrek", "https://electrek.co/feed/", "en", False),
    ("insideevs", "https://insideevs.com/rss/news/all/", "en", False),
    ("theverge-ai", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml", "en", False),
    ("theverge-transport", "https://www.theverge.com/rss/transportation/index.xml", "en", True),
]
# English Google News works and supports `when:` for recency.
GOOGLE_EN_QUERIES = ["electric car", "electric vehicle battery", "artificial intelligence"]

# Topic patterns (regex, matched case-insensitively with word boundaries).
EV_PATTERNS = [
    r"elektromobil\w*", r"električn\w* (?:automobil|vozil|kamion|autobus|skuter|bicikl)\w*",
    r"e-?auto\w*", r"punjač\w*", r"punjenj\w* (?:automobil|vozil|elektromobil)\w*",
    r"tesl[aeiou]\w*", r"\bbyd\b", r"rimac\w*", r"plug-in", r"hibrid\w*",
    r"електромобил\w*", r"електричн\w* (?:аутомобил|возил)\w*", r"тесл\w*",
    r"electric (?:vehicle|car|truck|bus|suv)s?", r"\bevs?\b", r"\bbev\b",
    r"charging (?:station|network)s?", r"\brivian\b", r"\blucid\b", r"\bpolestar\b",
    r"solid-state batter\w*", r"robotaxi\w*",
]
AI_PATTERNS = [
    r"veštačk\w* inteligencij\w*", r"\bai\b", r"\bchatgpt\b", r"\bopenai\b",
    r"\bgpt-?\d*\b", r"\bllm\w*", r"četbot\w*", r"chatbot\w*", r"autonomn\w* vož\w*",
    r"вештачк\w* интелигенциј\w*", r"\bаи\b",
    r"artificial intelligence", r"\bnvidia\b", r"\bgemini\b", r"\banthropic\b",
    r"self-driving", r"\bautopilot\b", r"\bhumanoid\b", r"machine learning",
]
EV_RE = [re.compile(r"(?<!\w)" + p, re.I) for p in EV_PATTERNS]
AI_RE = [re.compile(r"(?<!\w)" + p, re.I) for p in AI_PATTERNS]

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) StrujaNewsBot/2.0"}


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def strip_html(s):
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def parse_date(s):
    """RFC-822 (RSS) or ISO-8601 (Atom) -> aware datetime, or None."""
    if not s:
        return None
    s = s.strip()
    try:
        d = email.utils.parsedate_to_datetime(s)
        if d is not None:
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, IndexError):
        pass
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_rss(xml_bytes, source_tag, lang):
    items = []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return items
    for item in root.iter("item"):
        items.append({
            "title": strip_html(item.findtext("title") or ""),
            "link": (item.findtext("link") or "").strip(),
            "summary": strip_html(item.findtext("description") or "")[:1200],
            "published": (item.findtext("pubDate") or "").strip(),
            "source": source_tag,
            "lang": lang,
        })
    if not items:
        A = "{http://www.w3.org/2005/Atom}"
        for entry in root.iter(f"{A}entry"):
            link_el = entry.find(f"{A}link")
            summary = entry.findtext(f"{A}summary") or entry.findtext(f"{A}content") or ""
            items.append({
                "title": strip_html(entry.findtext(f"{A}title") or ""),
                "link": (link_el.get("href") if link_el is not None else "").strip(),
                "summary": strip_html(summary)[:1200],
                "published": (entry.findtext(f"{A}published")
                              or entry.findtext(f"{A}updated") or "").strip(),
                "source": source_tag,
                "lang": lang,
            })
    return items


def google_news_en(query):
    q = urllib.parse.quote(f"{query} when:2d")
    url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
    items = parse_rss(http_get(url), f"google-news-en:{query}", "en")
    for it in items:
        # Google titles end with " - Outlet"; keep the outlet separately
        m = re.match(r"^(.*) - ([^-]{2,60})$", it["title"])
        if m:
            it["title"], it["outlet"] = m.group(1).strip(), m.group(2).strip()
        it["summary"] = ""  # Google's description is just the title again
    return items


def topic_of(s):
    # title hits count double: general feeds mention "AI" in passing a lot
    ev = ai = 0
    for field, w in ((s["title"], 2), (s["summary"], 1)):
        ev += w * sum(1 for r in EV_RE if r.search(field))
        ai += w * sum(1 for r in AI_RE if r.search(field))
    if ev == 0 and ai == 0:
        return None, 0
    return ("ev" if ev >= ai else "ai"), ev + ai


def story_key(s):
    return re.sub(r"\W+", "", s["title"].lower())[:80]


def load_used():
    try:
        return set(json.load(open(USED_FILE, encoding="utf-8")).get("keys", []))
    except Exception:
        return set()


def mark_used(story):
    """Called by the writer once a story has been turned into a script."""
    used = load_used()
    used.add(story_key(story))
    os.makedirs(os.path.dirname(USED_FILE), exist_ok=True)
    json.dump({"keys": sorted(used)[-2000:]}, open(USED_FILE, "w", encoding="utf-8"),
              ensure_ascii=False, indent=0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=12, help="max stories to keep")
    ap.add_argument("--max-age-hours", type=float, default=72)
    ap.add_argument("--out", default=DEFAULT_OUT, help="output directory")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    now = datetime.now(timezone.utc)
    raw = []

    print("Fetching feeds...")
    for tag, url, lang, kw in SERBIAN_FEEDS + INTL_FEEDS:
        try:
            got = parse_rss(http_get(url), tag, lang)
            for g in got:
                g["needs_kw"] = kw
            print(f"  {tag}: {len(got)} items")
            raw.extend(got)
        except Exception as e:
            print(f"  [warn] {tag} failed: {e}", file=sys.stderr)
    for q in GOOGLE_EN_QUERIES:
        try:
            got = google_news_en(q)
            for g in got:
                g["needs_kw"] = False
            print(f"  google-en '{q}': {len(got)} items")
            raw.extend(got)
        except Exception as e:
            print(f"  [warn] google-en '{q}' failed: {e}", file=sys.stderr)

    used = load_used()
    seen, stories = set(), []
    dropped = {"old": 0, "offtopic": 0, "used": 0, "dup": 0}
    for s in raw:
        key = story_key(s)
        if not key or key in seen:
            dropped["dup"] += 1
            continue
        seen.add(key)
        if key in used:
            dropped["used"] += 1
            continue
        d = parse_date(s["published"])
        age_h = (now - d).total_seconds() / 3600 if d else None
        if age_h is None or age_h > args.max_age_hours:
            dropped["old"] += 1
            continue
        topic, hits = topic_of(s)
        if topic is None and s["needs_kw"]:
            dropped["offtopic"] += 1
            continue
        if topic is None:  # dedicated EV/AI feed without a keyword hit
            topic = "ev" if s["source"] in ("electrek", "insideevs") else "ai"
        s["topic"] = topic
        s["age_hours"] = round(age_h, 1)
        # rank: Serbian first, more keyword hits, fresher, has a real summary
        s["score"] = round((3.0 if s["lang"] == "sr" else 0.0) + min(hits, 4) * 0.5
                           - age_h / 24.0 + (0.5 if len(s["summary"]) > 80 else 0.0), 2)
        s.pop("needs_kw", None)
        stories.append(s)

    stories.sort(key=lambda s: s["score"], reverse=True)
    stories = stories[: args.limit]
    print(f"Filtered: kept {len(stories)}; dropped {dropped}")

    stamp = now.strftime("%Y%m%d-%H%M%S")
    payload = {"fetched_at": now.isoformat(), "count": len(stories), "stories": stories}
    for path in (os.path.join(args.out, f"stories-{stamp}.json"),
                 os.path.join(args.out, "latest.json")):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    for i, s in enumerate(stories, 1):
        print(f"  {i:2}. [{s['source']}|{s['topic']}|{s['age_hours']}h|{s['score']}] {s['title'][:80]}")
    if not stories:
        print("No fresh on-topic stories.", file=sys.stderr)
        sys.exit(3)


if __name__ == "__main__":
    main()
