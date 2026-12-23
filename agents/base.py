#!/usr/bin/env python3
"""
Shared foundations for the Struja agent team.

EpisodeJob  — a single episode's shared state (job.json) that every agent
              reads and writes. Agents communicate only through this.
Agent       — base class: each agent owns exactly one pipeline stage.

Stage flow:  writer -> visuals -> speaker -> editor -> publisher
"""
import json
import os
import sys
from datetime import datetime, timezone

# videofactory root (agents/ is one level down)
VF = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if VF not in sys.path:
    sys.path.insert(0, VF)

STAGES = ["writer", "visuals", "speaker", "editor", "publisher", "card"]
# soft stages may fail/skip without stopping the pipeline
SOFT_STAGES = {"visuals", "publisher", "card"}


class EpisodeJob:
    """Shared per-episode state. Persisted to <job_dir>/job.json."""

    def __init__(self, job_dir):
        self.dir = os.path.abspath(job_dir)
        os.makedirs(self.dir, exist_ok=True)
        self.state_path = os.path.join(self.dir, "job.json")
        self.state = self._load()

    @classmethod
    def new(cls, base_dir=None):
        base = base_dir or VF
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        return cls(os.path.join(base, "output", "jobs", stamp))

    @classmethod
    def load_latest(cls, base_dir=None):
        base = base_dir or VF
        jobs_dir = os.path.join(base, "output", "jobs")
        if not os.path.isdir(jobs_dir):
            return None
        jobs = sorted(os.listdir(jobs_dir))
        if not jobs:
            return None
        return cls(os.path.join(jobs_dir, jobs[-1]))

    def _load(self):
        if os.path.exists(self.state_path):
            try:
                return json.load(open(self.state_path, encoding="utf-8"))
            except json.JSONDecodeError:
                pass
        return {
            "id": os.path.basename(self.dir),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "stages": {s: {"status": "pending", "started": None,
                           "finished": None, "detail": None} for s in STAGES},
            "artifacts": {},
            "meta": {},
        }

    def save(self):
        json.dump(self.state, open(self.state_path, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)

    # -- generic key/value -------------------------------------------------
    def set(self, key, value):
        self.state.setdefault("meta", {})[key] = value
        self.save()

    def get(self, key, default=None):
        return self.state.get("meta", {}).get(key, default)

    # -- artifacts (file paths produced by agents) -------------------------
    def set_artifact(self, key, path):
        self.state.setdefault("artifacts", {})[key] = path
        self.save()

    def get_artifact(self, key):
        return self.state.get("artifacts", {}).get(key)

    def path_in(self, *parts):
        """A conventional path inside this job's directory."""
        return os.path.join(self.dir, *parts)

    # -- stage lifecycle ---------------------------------------------------
    def mark(self, stage, status, detail=None):
        now = datetime.now(timezone.utc).isoformat()
        st = self.state["stages"].setdefault(stage, {})
        if status == "running" and not st.get("started"):
            st["started"] = now
        st["status"] = status
        if status in ("done", "failed", "skipped"):
            st["finished"] = now
        if detail:
            st["detail"] = detail
        self.save()

    def stage_status(self, stage):
        return self.state["stages"].get(stage, {}).get("status", "pending")

    def summary(self):
        lines = [f"Job {self.state['id']}  ({self.dir})"]
        for s in STAGES:
            self.state["stages"].setdefault(s, {"status": "pending"})
        for s in STAGES:
            st = self.state["stages"].get(s, {})
            status = st.get("status", "pending")
            detail = st.get("detail") or ""
            lines.append(f"  {s:10} {status:8} {detail}")
        return "\n".join(lines)


class Agent:
    """Base class for a pipeline agent. Each agent owns one stage."""
    name = "base"

    def __init__(self, job):
        self.job = job
        self.vf = VF

    def log(self, msg):
        print(f"[{self.name}] {msg}", flush=True)

    def script_path(self, *parts):
        return os.path.join(self.vf, *parts)

    def run(self):
        raise NotImplementedError

    def execute(self):
        """Wrapper that marks running/done/failed around run()."""
        self.job.mark(self.name, "running")
        try:
            detail = self.run()
            if self.job.stage_status(self.name) != "skipped":
                self.job.mark(self.name, "done", detail)
            return True
        except Exception as e:
            self.job.mark(self.name, "failed", str(e))
            self.log(f"FAILED: {e}")
            return False
