#!/usr/bin/env python3
"""
B-roll fetcher — pulls relevant photos/clips for a topic.

Source: Pexels (free API, needs a key). Falls back gracefully to nothing if
no key is configured, so the editor can use animated backgrounds instead.

Key setup (free, ~1 min): https://www.pexels.com/api/  -> copy your key ->
    export PEXELS_API_KEY="..."   (or put it in config/pexels_key.txt)

Usage:
    python3 fetch_broll.py --query "electric car charging" --count 3 --out DIR
"""
import argparse
import json
import os
import sys
import urllib.request
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
VF = os.path.dirname(HERE)
UA = {"User-Agent": "StrujaNewsBot/1.0", "Authorization": ""}


def get_key():
    key = os.environ.get("PEXELS_API_KEY", "").strip()
    if key:
        return key
    keyfile = os.path.join(VF, "config", "pexels_key.txt")
    if os.path.exists(keyfile):
        return open(keyfile).read().strip()
    return ""


def pexels_get(url, key):
    req = urllib.request.Request(url, headers={"User-Agent": "StrujaNewsBot/1.0",
                                               "Authorization": key})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def download(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "StrujaNewsBot/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    with open(dest, "wb") as f:
        f.write(data)
    return dest


def fetch_photos(query, count, out_dir, key, start_index=0):
    os.makedirs(out_dir, exist_ok=True)
    url = ("https://api.pexels.com/v1/search?" +
           urllib.parse.urlencode({"query": query, "per_page": count, "orientation": "portrait"}))
    data = pexels_get(url, key)
    paths = []
    for i, ph in enumerate(data.get("photos", [])[:count]):
        # "portrait" is 800x1200, "large2x" ~1880px wide; prefer big for Ken Burns
        src = ph["src"].get("large2x") or ph["src"].get("portrait") or ph["src"].get("large")
        if not src:
            continue
        dest = os.path.join(out_dir, f"broll_{start_index + len(paths):02d}.jpg")
        try:
            download(src, dest)
            paths.append(dest)
        except Exception as e:
            print(f"  [warn] download failed: {e}", file=sys.stderr)
    return paths


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", required=True)
    ap.add_argument("--count", type=int, default=3)
    ap.add_argument("--out", default=os.path.join(VF, "output", "broll"))
    args = ap.parse_args()

    key = get_key()
    if not key:
        print("No Pexels API key configured. Set PEXELS_API_KEY or config/pexels_key.txt.")
        print("Editor will fall back to animated backgrounds.")
        sys.exit(0)

    paths = fetch_photos(args.query, args.count, args.out, key)
    # write a manifest for the editor
    manifest = os.path.join(args.out, "manifest.json")
    json.dump({"query": args.query, "paths": paths}, open(manifest, "w"), indent=2)
    print(f"Fetched {len(paths)} b-roll images for '{args.query}' -> {args.out}")
    for p in paths:
        print(f"  {p}")


if __name__ == "__main__":
    main()
