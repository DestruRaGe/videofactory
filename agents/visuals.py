#!/usr/bin/env python3
"""
VISUALS agent — owns stage 2: topic-relevant b-roll photos.

Reads:  job.meta.image_queries (English search queries from the writer)
Writes: <job>/broll/broll_NN.jpg + <job>/broll/credits.json

Sources, in order:
  1. Pexels   (higher quality; only if config/pexels_key.txt or PEXELS_API_KEY)
  2. Wikimedia Commons (free, no key, CC licensed -> credits required)

Soft stage: if nothing is found the editor falls back to animated gradients,
so the orchestrator does not stop the pipeline when this stage fails.
"""
import json
import os
import sys

from agents.base import Agent, VF

sys.path.insert(0, os.path.join(VF, "news"))
import fetch_commons  # noqa: E402
import fetch_broll  # noqa: E402  (Pexels)

FALLBACK = {
    "ev": ["electric car charging", "electric car", "electric car battery factory"],
    "ai": ["humanoid robot", "server room", "computer programming laptop"],
}


class VisualsAgent(Agent):
    name = "visuals"

    def run(self):
        queries = list(self.job.get("image_queries") or [])
        topic = self.job.get("topic") or "ev"
        # generic topic queries at the end guarantee *something* relevant
        for q in FALLBACK.get(topic, FALLBACK["ev"]):
            if q not in queries:
                queries.append(q)
        lines = self.job.get("line_count") or 10
        # fetch ~1 per line (capped) so scenes rarely repeat a photo
        want = max(6, min(12, lines + 1))
        out = self.job.path_in("broll")
        os.makedirs(out, exist_ok=True)
        for old in os.listdir(out):
            os.remove(os.path.join(out, old))

        credits = []
        key = fetch_broll.get_key()
        if key:
            self.log("Pexels key found")
            for q in queries[:3]:
                if len(credits) >= want:
                    break
                try:
                    paths = fetch_broll.fetch_photos(q, 2, out, key, start_index=len(credits))
                    credits += [{"file": os.path.basename(p), "source": "pexels", "query": q,
                                 "license": "Pexels License", "artist": "Pexels"} for p in paths]
                except Exception as e:
                    self.log(f"pexels '{q}' failed: {e}")

        if len(credits) < want:
            self.log(f"Wikimedia Commons: {queries}")
            credits += fetch_commons.fetch(queries, want - len(credits), out,
                                           start_index=len(credits))

        json.dump(credits, open(os.path.join(out, "credits.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        self.job.set("broll_count", len(credits))
        self.job.set_artifact("broll_credits", os.path.join(out, "credits.json"))
        if not credits:
            raise RuntimeError("no b-roll found (editor will use gradients)")
        for c in credits:
            self.log(f"  {c['file']}: {c.get('title', c.get('query'))[:60]} [{c['license']}]")
        return f"{len(credits)} images ({', '.join(sorted({c['source'] for c in credits}))})"


if __name__ == "__main__":
    from agents.base import EpisodeJob
    job = EpisodeJob.load_latest()
    ok = VisualsAgent(job).execute()
    print(job.summary())
    sys.exit(0 if ok else 1)
