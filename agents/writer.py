#!/usr/bin/env python3
"""
WRITER agent — owns stage 1: news fetching + monologue script generation.

Reads:  (nothing — it sources news itself)
Writes: <job>/script.json  and sets job.meta {story_title, speaker, speaker_name,
        image_queries, story_link}
"""
import json
import os
import subprocess
import sys

from agents.base import Agent


class WriterAgent(Agent):
    name = "writer"

    def run(self):
        # 1. fetch fresh, on-topic, not-yet-used news
        self.log("fetching news...")
        r = subprocess.run(
            [sys.executable, self.script_path("news", "fetch_news.py"), "--limit", "12"],
            capture_output=True, text=True, timeout=240,
        )
        if r.returncode != 0:
            raise RuntimeError(f"fetch_news failed: {r.stdout[-300:]} {r.stderr[-300:]}")

        # 2. generate the monologue (write_script picks the best UNUSED story,
        #    handles speaker rotation, and marks the story as used on success)
        script_out = self.job.path_in("script.json")
        r = subprocess.run(
            [sys.executable, self.script_path("scripts", "write_script.py"), "--out", script_out],
            capture_output=True, text=True, timeout=900,
        )
        if r.returncode != 0:
            raise RuntimeError(f"write_script failed: {r.stdout[-300:]} {r.stderr[-300:]}")

        script = json.load(open(script_out, encoding="utf-8"))
        story = script.get("story") or {}
        self.job.set("story_title", script.get("story_title"))
        self.job.set("headline", script.get("headline"))
        self.job.set("story_link", story.get("link"))
        self.job.set("story_source", story.get("outlet") or story.get("source"))
        self.job.set("topic", story.get("topic"))
        self.job.set("speaker", script.get("speaker"))
        self.job.set("speaker_name", script.get("speaker_name"))
        self.job.set("line_count", script.get("line_count"))
        self.job.set("image_queries", script.get("image_queries"))
        self.job.set_artifact("script", script_out)
        self.log(f"story: {script.get('story_title', '')[:70]}")
        self.log(f"script ready: {script.get('line_count')} lines by {script.get('speaker_name')}")
        return f"{script.get('line_count')} lines, speaker={script.get('speaker')}"


if __name__ == "__main__":
    from agents.base import EpisodeJob
    job = EpisodeJob.new()
    ok = WriterAgent(job).execute()
    print(job.summary())
    sys.exit(0 if ok else 1)
