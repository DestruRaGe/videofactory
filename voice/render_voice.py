#!/usr/bin/env python3
"""
Chunked, crash-safe TTS renderer for Struja.

Engines (config/team.json -> tts.engine, or --engine):
  edge       Microsoft edge-tts, real Serbian voices (sr-RS-*). Online, free,
             no local CPU/AVX load -> crash-proof. DEFAULT.
  omnivoice  Local VoiceStudio/OmniVoice backend on :3900. Heavy CPU AVX load
             -> MUST stay chunked with cooldowns (see HANDOFF §6). Its default
             voice sounds Croatian; kept only as a fallback.

Each script line is split into short sentence chunks (<= tts.max_line_chars),
every chunk is its own request, all clips are normalised to 24 kHz mono s16
WAV and joined in Python (exact sample counts -> exact timings).

Outputs:
  <out>.wav               the episode track (loudness-normalised)
  <out_dir>/timings.json  per-line start/end + per-word timings (edge only),
                          consumed by the editor so captions/scenes match audio
  <out_dir>/lines/        per-line WAVs (job-local, never shared between jobs)

Usage:
    python3 render_voice.py SCRIPT.json OUT.wav [--engine edge|omnivoice]
"""
import argparse
import asyncio
import glob
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
VF = os.path.dirname(HERE)
CFG = json.load(open(os.path.join(VF, "config", "team.json"), encoding="utf-8"))
TTS = CFG.get("tts", {})
BACKEND = TTS.get("backend", "http://localhost:3900")
PAUSE_S = TTS.get("pause_between_lines_ms", 350) / 1000.0
CHUNK_GAP_S = 0.12
COOLDOWN_S = TTS.get("cooldown_between_lines_ms", 1200) / 1000.0
MAX_CHARS = TTS.get("max_line_chars", 220)
SR = 24000
TEAM = {m["id"]: m for m in CFG.get("team", [])}


# ---------------------------------------------------------------- helpers ---
def split_chunks(text, limit=MAX_CHARS):
    """Split into sentence chunks <= limit chars (never truncates content)."""
    sentences = re.split(r"(?<=[.!?…])\s+", text.strip())
    chunks, cur = [], ""
    for s in sentences:
        while len(s) > limit:  # very long sentence: break at a comma/space
            cut = max(s.rfind(", ", 0, limit), s.rfind(" ", 0, limit))
            cut = cut if cut > limit // 3 else limit
            piece, s = s[:cut + 1].strip(), s[cut + 1:].strip()
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(piece)
        if cur and len(cur) + 1 + len(s) > limit:
            chunks.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c]


def to_pcm(src, dst):
    """Any audio -> 24 kHz mono s16 WAV. Returns duration in seconds."""
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-ac", "1", "-ar", str(SR),
                        "-sample_fmt", "s16", dst], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg convert failed: {r.stderr[-200:]}")
    with wave.open(dst) as w:
        return w.getnframes() / w.getframerate()


def read_frames(path):
    with wave.open(path) as w:
        return w.readframes(w.getnframes())


def silence(seconds):
    return b"\x00\x00" * int(round(seconds * SR))


def write_wav(path, frames):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(frames)


# ----------------------------------------------------------------- engines ---
# Microsoft's sr-RS neural voices (Nicholas, Sophie) are trained on CYRILLIC.
# Fed Serbian LATIN text they read it as a foreign language (verified
# 2026-12-19 with whisper: Latin "Tri miliona evra..." -> English/Albanian
# gibberish; the same sentence in Cyrillic -> transcribed word-for-word).
# So: transliterate to Cyrillic for TTS only; scripts/captions stay Latin.
_LAT2CYR_DI = {"lj": "љ", "nj": "њ", "dž": "џ", "Lj": "Љ", "Nj": "Њ", "Dž": "Џ",
               "LJ": "Љ", "NJ": "Њ", "DŽ": "Џ"}
_LAT2CYR = dict(zip("abvgdđežzijklmnoprstćufhcčšABVGDĐEŽZIJKLMNOPRSTĆUFHCČŠ",
                    "абвгдђежзијклмнопрстћуфхцчшАБВГДЂЕЖЗИЈКЛМНОПРСТЋУФХЦЧШ"))
_CYR2LAT = {c: l for l, c in _LAT2CYR.items()}
_CYR2LAT.update({"љ": "lj", "њ": "nj", "џ": "dž", "Љ": "Lj", "Њ": "Nj", "Џ": "Dž"})
# words that are foreign names/acronyms: leave in Latin (read as-is)
_FOREIGN = re.compile(r"[qwxyQWXY]|ch|sh|th|ph|ee|oo|ck|^[A-Z0-9]{2,}$|[a-z][A-Z]")


def lat_to_cyr(text):
    def word(m):
        w = m.group(0)
        if _FOREIGN.search(w):
            return w
        out, i = [], 0
        while i < len(w):
            if w[i:i + 2] in _LAT2CYR_DI:
                out.append(_LAT2CYR_DI[w[i:i + 2]])
                i += 2
            else:
                out.append(_LAT2CYR.get(w[i], w[i]))
                i += 1
        return "".join(out)
    return re.sub(r"[A-Za-zČĆŽŠĐčćžšđ]+", word, text)


def cyr_to_lat(text):
    return "".join(_CYR2LAT.get(c, c) for c in text)


def edge_render(text, mp3_path, voice, rate, pitch, retries=3):
    """edge-tts one chunk -> mp3 + word timings [(word, start_s, end_s)]."""
    import edge_tts
    if voice.lower().startswith("sr-"):
        text = lat_to_cyr(text)

    async def _go():
        words = []
        comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
        with open(mp3_path, "wb") as f:
            async for ch in comm.stream():
                if ch["type"] == "audio":
                    f.write(ch["data"])
                elif ch["type"] == "WordBoundary":
                    st = ch["offset"] / 1e7
                    words.append((cyr_to_lat(ch["text"]), round(st, 3), round(st + ch["duration"] / 1e7, 3)))
        return words

    last = None
    for attempt in range(retries):
        try:
            words = asyncio.run(_go())
            if os.path.getsize(mp3_path) < 1000:
                raise RuntimeError("tiny/empty audio")
            return words
        except Exception as e:  # network hiccups are the usual cause
            last = e
            time.sleep(2 + attempt * 3)
    raise RuntimeError(f"edge-tts failed: {last}")


def omnivoice_health():
    try:
        with urllib.request.urlopen(f"{BACKEND}/health", timeout=5) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def omnivoice_render(text, wav_path, voice="alloy", retries=2):
    payload = json.dumps({"model": "tts-1", "voice": voice, "input": text,
                          "response_format": "wav"}).encode("utf-8")
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(f"{BACKEND}/v1/audio/speech", data=payload,
                                         headers={"Content-Type": "application/json"},
                                         method="POST")
            with urllib.request.urlopen(req, timeout=180) as r:
                data = r.read()
            if not data:
                raise RuntimeError("empty response")
            open(wav_path, "wb").write(data)
            return []  # no word timings
        except Exception as e:
            last = e
            time.sleep(3)
    raise RuntimeError(f"omnivoice failed: {last}")


def warm_omnivoice_cache():
    blob = glob.glob(os.path.expanduser(
        "~/.cache/huggingface/hub/models--k2-fsa--OmniVoice/snapshots/*/model.safetensors"))
    if blob:
        subprocess.run(["dd", f"if={blob[0]}", "of=/dev/null", "bs=16M"],
                       capture_output=True, timeout=120)


# -------------------------------------------------------------------- main ---
def render_chunk(engine, text, base, speaker):
    """Render one chunk with `engine`; returns (pcm_wav_path, duration, words)."""
    member = TEAM.get(speaker, {})
    pcm = base + ".wav"
    if engine == "edge":
        raw = base + ".mp3"
        words = edge_render(text, raw, member.get("voice", "sr-RS-NicholasNeural"),
                            member.get("rate", "+0%"), member.get("pitch", "+0Hz"))
    else:
        raw = base + ".raw.wav"
        words = omnivoice_render(text, raw, member.get("omnivoice_voice", "alloy"))
    dur = to_pcm(raw, pcm)
    os.remove(raw)
    return pcm, dur, words


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("script")
    ap.add_argument("out")
    ap.add_argument("--engine", choices=["edge", "omnivoice"], default=TTS.get("engine", "edge"))
    args = ap.parse_args()

    data = json.load(open(args.script, encoding="utf-8"))
    lines = [l for l in data["lines"] if l.get("text", "").strip()]
    out_dir = os.path.dirname(os.path.abspath(args.out))
    lines_dir = os.path.join(out_dir, "lines")
    os.makedirs(lines_dir, exist_ok=True)
    for old in glob.glob(os.path.join(lines_dir, "*")):
        os.remove(old)

    engine = args.engine
    fallback = TTS.get("fallback_engine")
    if engine == "omnivoice" or fallback == "omnivoice":
        if omnivoice_health() is None:
            if engine == "omnivoice":
                print(f"OmniVoice backend not reachable at {BACKEND}", file=sys.stderr)
                sys.exit(2)
            fallback = None
        else:
            warm_omnivoice_cache()
    print(f"Engine: {engine} (fallback: {fallback or 'none'}); {len(lines)} lines")

    track = bytearray()
    timings = []
    t = 0.0
    for i, line in enumerate(lines):
        speaker = line.get("speaker", data.get("speaker", "host"))
        chunks = split_chunks(line["text"])
        line_frames = bytearray()
        line_words = []
        used_engine = engine
        for j, chunk in enumerate(chunks):
            base = os.path.join(lines_dir, f"line_{i:03d}_{j:02d}")
            try:
                pcm, dur, words = render_chunk(used_engine, chunk, base, speaker)
            except Exception as e:
                if not fallback or used_engine == fallback:
                    raise
                print(f"    [{used_engine} failed: {e}] -> {fallback}")
                used_engine = fallback
                pcm, dur, words = render_chunk(used_engine, chunk, base, speaker)
            offset = len(line_frames) / 2 / SR
            line_words += [{"w": w, "s": round(offset + s, 3), "e": round(offset + e, 3)}
                           for w, s, e in words]
            line_frames += read_frames(pcm)
            os.remove(pcm)
            if j < len(chunks) - 1:
                line_frames += silence(CHUNK_GAP_S)
            if used_engine == "omnivoice":
                time.sleep(COOLDOWN_S)  # keep CPU load bursty (crash-safety)

        line_dur = len(line_frames) / 2 / SR
        write_wav(os.path.join(lines_dir, f"line_{i:03d}.wav"), bytes(line_frames))
        timings.append({"index": i, "text": line["text"], "start": round(t, 3),
                        "end": round(t + line_dur, 3), "engine": used_engine,
                        "words": line_words})
        print(f"  [{i:02d}] {line_dur:5.1f}s  {line['text'][:70]}")
        track += line_frames
        t += line_dur
        if i < len(lines) - 1:
            track += silence(PAUSE_S)
            t += PAUSE_S

    if not timings:
        print("No lines rendered.", file=sys.stderr)
        sys.exit(4)

    raw_track = os.path.join(out_dir, "_track_raw.wav")
    write_wav(raw_track, bytes(track))
    # loudness-normalise for social platforms (~-14 LUFS); keeps duration
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", raw_track,
                        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", "48000", "-ac", "1",
                        args.out], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        os.replace(raw_track, args.out)
    else:
        os.remove(raw_track)

    total = len(track) / 2 / SR
    json.dump({"engine": engine, "duration": round(total, 3), "pause_s": PAUSE_S,
               "lines": timings},
              open(os.path.join(out_dir, "timings.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"\nEpisode track: {args.out} ({total:.1f}s, {len(timings)} lines)")


if __name__ == "__main__":
    main()
