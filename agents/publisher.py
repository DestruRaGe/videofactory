#!/usr/bin/env python3
"""
PUBLISHER agent — owns stage 5: upload the episode + write post text.

Reads:  <job>/video.mp4, job.meta (headline, story, speaker), broll credits
Writes: <job>/post.txt (title/description/hashtags — for manual TikTok/IG
        posting), job.meta {youtube_url, facebook_reel_id}; or marks "skipped"

Credentials: config/publish_credentials.json
  {
    "youtube":  {"client_id": "...apps.googleusercontent.com",
                 "client_secret": "...", "refresh_token": "...",
                 "privacy": "public"},           # or "unlisted"/"private"
    "facebook": {"page_id": "...", "page_token": "..."}   # long-lived Page token
  }
Until that file exists this agent writes post.txt and skips the uploads.

!! YouTube: API projects that have not passed Google's audit upload as
   PRIVATE-locked videos regardless of "privacy". Request the audit
   (YouTube API Services form) or publish manually until approved.
!! Facebook Reels code follows Meta's documented 3-phase video_reels flow but
   has NOT been tested against a real Page yet.
"""
import json
import os
import sys
import urllib.parse
import urllib.request

from agents.base import Agent, VF

CRED_FILE = os.path.join(VF, "config", "publish_credentials.json")
GRAPH = "https://graph.facebook.com/v21.0"
HASHTAGS = {
    "ev": ["#elektromobili", "#električniautomobili", "#EV", "#Srbija", "#Struja"],
    "ai": ["#veštačkainteligencija", "#AI", "#tehnologija", "#Srbija", "#Struja"],
}


def load_creds():
    try:
        return json.load(open(CRED_FILE, encoding="utf-8"))
    except Exception:
        return {}


def build_post(job):
    topic = job.get("topic") or "ev"
    headline = (job.get("headline") or job.get("story_title") or "Struja").strip()
    title = f"{headline} #Shorts"[:100]
    lines = [headline, ""]
    if job.get("story_source") or job.get("story_link"):
        lines.append(f"Izvor: {job.get('story_source') or ''} {job.get('story_link') or ''}".strip())
    lines.append(f"Govori: {job.get('speaker_name') or ''} — Struja, AI i elektromobili za Balkan.")
    cpath = job.path_in("broll", "credits.json")
    if os.path.exists(cpath):
        credits = [c for c in json.load(open(cpath, encoding="utf-8"))
                   if c.get("source") == "wikimedia-commons"]
        if credits:
            lines += ["", "Fotografije (Wikimedia Commons):"]
            lines += [f"- {c['artist']}, {c['license']}: {c['page']}" for c in credits]
    lines += ["", " ".join(HASHTAGS.get(topic, HASHTAGS["ev"]) + ["#Shorts"])]
    description = "\n".join(lines)[:4900]
    tags = [h.lstrip("#") for h in HASHTAGS.get(topic, HASHTAGS["ev"])]
    return title, description, tags


# ------------------------------------------------------------------ YouTube --
def youtube_access_token(yt):
    data = urllib.parse.urlencode({
        "client_id": yt["client_id"], "client_secret": yt["client_secret"],
        "refresh_token": yt["refresh_token"], "grant_type": "refresh_token",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())["access_token"]


def youtube_upload(video_path, yt, title, description, tags):
    token = youtube_access_token(yt)
    metadata = json.dumps({
        "snippet": {"title": title, "description": description, "tags": tags,
                    "categoryId": "28", "defaultLanguage": "sr", "defaultAudioLanguage": "sr"},
        "status": {"privacyStatus": yt.get("privacy", "public"),
                   "selfDeclaredMadeForKids": False},
    }).encode("utf-8")
    init = urllib.request.Request(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        data=metadata, method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json; charset=UTF-8",
                 "X-Upload-Content-Type": "video/mp4",
                 "X-Upload-Content-Length": str(os.path.getsize(video_path))})
    with urllib.request.urlopen(init, timeout=30) as r:
        upload_url = r.headers.get("Location")
    if not upload_url:
        raise RuntimeError("no upload URL from YouTube")
    body = open(video_path, "rb").read()
    put = urllib.request.Request(upload_url, data=body, method="PUT",
                                 headers={"Content-Type": "video/mp4"})
    with urllib.request.urlopen(put, timeout=600) as r:
        vid_id = json.loads(r.read().decode())["id"]
    return f"https://www.youtube.com/shorts/{vid_id}", vid_id


# ----------------------------------------------------------- Facebook Reels --
def _graph_post(url, fields, timeout=60):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def facebook_reel(video_path, fb, description):
    """Meta's 3-phase Reels upload: start -> rupload bytes -> finish/publish."""
    page, token = fb["page_id"], fb["page_token"]
    start = _graph_post(f"{GRAPH}/{page}/video_reels",
                        {"upload_phase": "start", "access_token": token})
    video_id = start["video_id"]
    upload_url = start.get("upload_url") or \
        f"https://rupload.facebook.com/video-upload/v21.0/{video_id}"
    data = open(video_path, "rb").read()
    req = urllib.request.Request(upload_url, data=data, method="POST", headers={
        "Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(data))})
    with urllib.request.urlopen(req, timeout=600) as r:
        if not json.loads(r.read().decode()).get("success"):
            raise RuntimeError("rupload did not report success")
    fin = _graph_post(f"{GRAPH}/{page}/video_reels", {
        "upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED",
        "description": description, "access_token": token})
    if not fin.get("success", True):
        raise RuntimeError(f"finish failed: {fin}")
    return video_id


class PublisherAgent(Agent):
    name = "publisher"

    def run(self):
        video = self.job.get_artifact("video") or self.job.path_in("video.mp4")
        if not os.path.exists(video):
            raise RuntimeError("no video.mp4 in job — run the editor first")

        title, description, tags = build_post(self.job)
        post_path = self.job.path_in("post.txt")
        with open(post_path, "w", encoding="utf-8") as f:
            f.write(f"{title}\n\n{description}\n")
        self.job.set_artifact("post", post_path)
        self.log(f"post text -> {post_path}")

        creds = load_creds()
        yt, fb = creds.get("youtube"), creds.get("facebook")
        if not yt and not fb:
            self.job.mark(self.name, "skipped",
                          "no credentials (config/publish_credentials.json); post.txt written")
            self.log("SKIPPED uploads: no publish credentials configured.")
            return "skipped"

        results, errors = [], []
        if yt:
            try:
                url, vid = youtube_upload(video, yt, title, description, tags)
                self.job.set("youtube_url", url)
                results.append(f"youtube:{url}")
                self.log(f"uploaded to YouTube: {url}")
            except Exception as e:
                errors.append(f"youtube: {e}")
                self.log(f"YouTube upload failed: {e}")
        if fb:
            try:
                rid = facebook_reel(video, fb, f"{title}\n\n{description}")
                self.job.set("facebook_reel_id", rid)
                results.append(f"facebook:{rid}")
                self.log(f"uploaded Facebook Reel: {rid}")
            except Exception as e:
                errors.append(f"facebook: {e}")
                self.log(f"Facebook upload failed: {e}")

        if not results:
            raise RuntimeError("all uploads failed: " + "; ".join(errors))
        return "; ".join(results + [f"FAILED {e}" for e in errors])


if __name__ == "__main__":
    from agents.base import EpisodeJob
    job = EpisodeJob.load_latest()
    ok = PublisherAgent(job).execute()
    print(job.summary())
    sys.exit(0 if ok else 1)
