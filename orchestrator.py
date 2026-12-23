#!/usr/bin/env python3
"""
ORCHESTRATOR — runs the Struja agent team end-to-end.

Flow:  writer -> visuals -> speaker -> editor -> publisher
Each agent owns one stage and communicates only through the shared job.json.
Hard stages stop the run on failure; soft stages (visuals, publisher) may
fail or skip without stopping it.

Usage:
    python3 orchestrator.py                  # fresh episode, full pipeline
    python3 orchestrator.py --resume         # latest job: re-run only stages not yet done
    python3 orchestrator.py --stage editor   # run exactly one stage on the latest job
    python3 orchestrator.py --no-publish     # everything except the upload
    python3 orchestrator.py --card           # headline card mode (writer+visuals+card)
"""
import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
import urllib.request

from agents.base import EpisodeJob, SOFT_STAGES, VF
from agents.writer import WriterAgent
from agents.visuals import VisualsAgent
from agents.speaker import SpeakerAgent
from agents.editor import EditorAgent
from agents.publisher import PublisherAgent
from agents.card import CardAgent

AGENTS = [WriterAgent, VisualsAgent, SpeakerAgent, EditorAgent, PublisherAgent, CardAgent]
# card mode: only these stages run (a headline card needs no audio/video)
CARD_STAGES = {"writer", "visuals", "card"}
LOCK = os.path.join(VF, "output", ".orchestrator.lock")


def tts_engine():
    try:
        cfg = json.load(open(os.path.join(VF, "config", "team.json"), encoding="utf-8"))
        return cfg.get("tts", {}).get("engine", "edge")
    except Exception:
        return "edge"


def ensure_backend():
    """Start the VoiceStudio/OmniVoice backend (CPU-pinned, crash-safe recipe).
    Only needed when tts.engine == "omnivoice"."""
    def up():
        try:
            with urllib.request.urlopen("http://localhost:3900/health", timeout=3):
                return True
        except Exception:
            return False

    if up():
        return True
    runtime = os.path.expanduser("~/.config/VoiceStudio/runtime/project")
    if not os.path.isdir(runtime):
        return False
    subprocess.Popen(
        ["setsid", "nohup", "taskset", "-c", "0-11", "env",
         "OMNIVOICE_DEVICE=cpu", "CUDA_VISIBLE_DEVICES=", "HF_DEACTIVATE_ASYNC_LOAD=1",
         "OMP_NUM_THREADS=4", "MKL_NUM_THREADS=4", "PYTHONUNBUFFERED=1",
         ".venv/bin/python", "backend/main.py"],
        cwd=runtime,
        stdout=open(os.path.join(VF, "backend-cpu.log"), "a"),
        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
    )
    for _ in range(36):
        time.sleep(5)
        if up():
            return True
    return False


def llama_up():
    try:
        with urllib.request.urlopen("http://localhost:8080/v1/models", timeout=5):
            return True
    except Exception:
        return False


def run_pipeline(job, only=None, resume=False, publish=True, card_mode=False):
    for A in AGENTS:
        if only and A.name != only:
            continue
        if card_mode and not only and A.name not in CARD_STAGES:
            continue
        if not publish and A.name == "publisher" and not only:
            continue
        if resume and job.stage_status(A.name) in ("done", "skipped"):
            print(f"[orchestrator] {A.name}: already {job.stage_status(A.name)}, skipping")
            continue
        ok = A(job).execute()
        if not ok and A.name not in SOFT_STAGES:
            print(f"\n[orchestrator] stage '{A.name}' failed — stopping.", file=sys.stderr)
            return False
        if not ok:
            print(f"[orchestrator] soft stage '{A.name}' failed — continuing.", file=sys.stderr)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--resume", action="store_true", help="continue the latest job")
    ap.add_argument("--stage", choices=[A.name for A in AGENTS], help="run one stage on the latest job")
    ap.add_argument("--no-publish", action="store_true", help="skip the upload stage")
    ap.add_argument("--card", action="store_true",
                    help="headline card mode: writer + visuals + card only (no audio/video)")
    args = ap.parse_args()

    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one episode at a time
    except BlockingIOError:
        print("Another orchestrator run is in progress.", file=sys.stderr)
        sys.exit(75)

    if args.resume or args.stage:
        job = EpisodeJob.load_latest()
        if job is None:
            print("No existing job to resume.", file=sys.stderr)
            sys.exit(1)
    else:
        job = EpisodeJob.new()

    print("=== STRUJA AGENT TEAM ===")
    print(f"job: {job.dir}\n")

    needs_llama = (args.stage in (None, "writer")) and job.stage_status("writer") != "done"
    if needs_llama and not llama_up():
        print("[orchestrator] llama-server on :8080 is not reachable — writer will fail.",
              file=sys.stderr)
    if tts_engine() == "omnivoice" and job.stage_status("speaker") != "done":
        if not ensure_backend():
            print("[orchestrator] WARNING: OmniVoice backend not available.", file=sys.stderr)

    ok = run_pipeline(job, only=args.stage, resume=args.resume,
                      publish=not args.no_publish, card_mode=args.card)
    print("\n=== FINAL STATE ===")
    print(job.summary())
    video = job.get_artifact("video")
    card = job.get_artifact("card")
    if video:
        print(f"\nVideo: {video}")
    if card:
        print(f"Card:  {card}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
