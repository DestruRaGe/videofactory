#!/usr/bin/env python3
"""
Free b-roll from Wikimedia Commons (no API key).

For each English query: search the File: namespace for bitmaps, keep only
freely licensed (CC0 / Public domain / CC BY / CC BY-SA), reasonably large
photos, skip logos/maps/diagrams, download a 1600px rendition as JPG, and
write credits.json (CC BY/BY-SA require attribution -> the publisher puts
these credits in the video description).

Usage:
    python3 fetch_commons.py --query "Tesla Model Y" --query "EV charging" --count 6 --out DIR
"""
import argparse
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

API = "https://commons.wikimedia.org/w/api.php"
# Wikimedia asks bots for a descriptive User-Agent.
UA = {"User-Agent": "StrujaVideoBot/2.0 (personal news-video project; python-urllib)"}

LICENSE_OK = re.compile(r"^(cc0|public domain|pd\b|pd-|cc by(-sa)? ?\d|cc by(-sa)?$)", re.I)
BAD_TITLE = re.compile(r"logo|map|diagram|chart|graph|flag|coat.of.arms|icon|screenshot|"
                       r"signature|plan\b|scheme|infographic|timeline|statistic|poster|"
                       r"wallpaper|lock.?screen|aerial|sunset|sunrise|panorama|"
                       r"\.svg|\.gif|\.tif", re.I)


def relevance_score(title, query):
    """How many query terms (3+ chars) appear in the file title. Ranks photos
    whose title actually matches the search over loose keyword hits — e.g.
    'Laptop Programmcode' beats a generic 'Laptop computer' for 'programming laptop'."""
    t = (title or "").lower()
    terms = [w for w in re.findall(r"[a-z]{3,}", (query or "").lower())]
    if not terms:
        return 0.0
    hits = sum(1 for term in terms if term in t)
    return hits / len(terms)


def api(params, timeout=30, retries=4):
    """GET the API; retries on transient errors (e.g. cirrussearch-too-busy-error,
    which Commons returns quite often under load)."""
    params = dict(params, format="json", formatversion="2", maxlag="5")
    url = API + "?" + urllib.parse.urlencode(params)
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode())
            if "error" not in data:
                return data
            last = data["error"].get("code")
        except Exception as e:
            last = e
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"Commons API failed: {last}")


def clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s or ""))).strip()


def search(query, limit=30):
    data = api({
        "action": "query", "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap", "gsrnamespace": "6", "gsrlimit": str(limit),
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": "1600",
        "iiextmetadatafilter": "LicenseShortName|Artist|DateTimeOriginal",
    })
    pages = sorted(data.get("query", {}).get("pages", []), key=lambda p: p.get("index", 99))
    out = []
    for p in pages:
        ii = (p.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata", {})
        lic = clean(meta.get("LicenseShortName", {}).get("value", ""))
        w, h = ii.get("width", 0), ii.get("height", 0)
        if ii.get("mime") != "image/jpeg":  # photos; PNGs are mostly charts/renders
            continue
        if BAD_TITLE.search(p["title"]) or not LICENSE_OK.search(lic):
            continue
        if w < 900 or h < 700 or w / max(h, 1) > 2.6:  # tiny or panorama
            continue
        out.append({
            "title": p["title"],
            "url": ii.get("thumburl") or ii.get("url"),
            "page": ii.get("descriptionurl"),
            "license": lic,
            "artist": clean(meta.get("Artist", {}).get("value", ""))[:120] or "unknown",
            "width": w, "height": h,
            "query": query,
            "score": relevance_score(p["title"], query),
        })
    # most relevant first (the round-robin in fetch() then picks the best matches)
    out.sort(key=lambda c: c["score"], reverse=True)
    return out


def download_jpg(url, dest):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    tmp = dest + ".src"
    open(tmp, "wb").write(data)
    # normalise to baseline JPG (handles png/webp/CMYK/EXIF rotation)
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", tmp, "-frames:v", "1",
                        "-q:v", "3", dest], capture_output=True, text=True, timeout=60)
    os.remove(tmp)
    if r.returncode != 0 or not os.path.exists(dest):
        raise RuntimeError(r.stderr[-200:])
    return dest


def fetch(queries, count, out_dir, start_index=0):
    os.makedirs(out_dir, exist_ok=True)
    per_query = {}
    for q in queries:
        try:
            per_query[q] = search(q)
        except Exception as e:
            print(f"  [warn] search '{q}' failed: {e}", file=sys.stderr)
            per_query[q] = []
        print(f"  '{q}': {len(per_query[q])} usable")
        time.sleep(0.5)
    # round-robin across queries so every query contributes
    picked, seen = [], set()
    while len(picked) < count and any(per_query.values()):
        for q in queries:
            if per_query[q] and len(picked) < count:
                c = per_query[q].pop(0)
                if c["title"] not in seen:
                    seen.add(c["title"])
                    picked.append(c)
    credits = []
    for i, c in enumerate(picked):
        dest = os.path.join(out_dir, f"broll_{start_index + i:02d}.jpg")
        try:
            download_jpg(c["url"], dest)
            c["file"] = os.path.basename(dest)
            c["source"] = "wikimedia-commons"
            credits.append(c)
        except Exception as e:
            print(f"  [warn] download {c['title']} failed: {e}", file=sys.stderr)
        time.sleep(0.3)
    return credits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", action="append", required=True)
    ap.add_argument("--count", type=int, default=6)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    credits = fetch(args.query, args.count, args.out)
    json.dump(credits, open(os.path.join(args.out, "credits.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"Fetched {len(credits)} images -> {args.out}")
    for c in credits:
        print(f"  {c['file']}  {c['title'][:60]}  [{c['license']}, {c['artist'][:30]}]")


if __name__ == "__main__":
    main()
