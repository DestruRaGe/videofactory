#!/usr/bin/env bash
# run_episode.sh — produce a full episode via the Struja agent team.
#
# Usage:
#   ./run_episode.sh              # fresh episode: writer -> speaker -> editor -> publisher
#   ./run_episode.sh --resume     # continue the latest job from where it stopped
#   ./run_episode.sh --stage editor   # run a single stage on the latest job
set -euo pipefail
VF="$(cd "$(dirname "$0")" && pwd)"
cd "$VF"
exec python3 orchestrator.py "$@"
