#!/usr/bin/env python3
"""
SPEAKER agent — owns stage 3: chunked TTS in the character's Serbian voice.

Reads:  <job>/script.json  (from the writer)
Writes: <job>/track.wav, <job>/timings.json, <job>/lines/*.wav
Engine: config/team.json tts.engine ("edge" = real sr-RS voices, default;
        "omnivoice" = local backend, crash-sensitive, see HANDOFF §6).
"""
import json
import os
import subprocess
import sys

from agents.base import Agent


class SpeakerAgent(Agent):
    name = "speaker"

    def run(self):
        script_path = self.job.get_artifact("script") or self.job.path_in("script.json")
        if not os.path.exists(script_path):
            raise RuntimeError("no script.json in job — run the writer first")

        track_path = self.job.path_in("track.wav")
        self.log(f"rendering voice -> {track_path}")
        r = subprocess.run(
            [sys.executable, self.script_path("voice", "render_voice.py"), script_path, track_path],
            capture_output=True, text=True, timeout=1200,
        )
        print(r.stdout[-1500:], flush=True)
        if r.returncode != 0:
            raise RuntimeError(f"render_voice failed: {r.stdout[-300:]} {r.stderr[-400:]}")
        if not os.path.exists(track_path):
            raise RuntimeError("render_voice produced no track")

        timings = json.load(open(self.job.path_in("timings.json"), encoding="utf-8"))
        self.job.set("audio_duration_s", timings["duration"])
        self.job.set("tts_engine", timings["engine"])
        self.job.set_artifact("track", track_path)
        self.job.set_artifact("timings", self.job.path_in("timings.json"))
        return f"track {timings['duration']:.1f}s via {timings['engine']}"


if __name__ == "__main__":
    from agents.base import EpisodeJob
    job = EpisodeJob.load_latest()
    ok = SpeakerAgent(job).execute()
    print(job.summary())
    sys.exit(0 if ok else 1)
