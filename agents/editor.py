#!/usr/bin/env python3
"""
EDITOR agent — owns stage 4: assemble the vertical episode video WITH MOTION.

Reads:  <job>/script.json, <job>/track.wav, <job>/timings.json (from speaker),
        optional <job>/broll/*.jpg (from visuals)
Writes: <job>/video.mp4  (1080x1920, 30 fps, h264 + aac)

Timeline: one scene per script line. Scene boundaries come from timings.json
and are computed on a global frame grid, so video and audio stay in sync for
the whole episode (the old editor drifted ~0.15 s per line and then cut the
end of the audio with -shortest).

Scene background, in priority order:
  1. b-roll photo, cover-cropped to 9:16 (never stretched) with a varied
     Ken Burns move (zoom in / zoom out / pan right / pan up)
  2. animated gradient in the speaker's colour (fallback)

Overlays: brand + speaker badge, headline on the first scene, word-group
captions timed to the voice (edge-tts word boundaries; falls back to a
wrapped full-line caption), photo credit, and a progress bar.

CPU note: x264 runs with a capped thread count (config video.encode_threads)
to keep load moderate on this crash-prone machine.
"""
import glob
import json
import os
import subprocess
import sys
import textwrap

from agents.base import Agent, VF

FONT_BOLD = "/usr/share/fonts/julietaula-montserrat-fonts/Montserrat-Bold.otf"
FONT_REG = "/usr/share/fonts/julietaula-montserrat-fonts/Montserrat-Regular.otf"
W, H, FPS = 1080, 1920, 30
PREP_W, PREP_H = 1620, 2880  # 1.5x canvas so zoompan moves are smooth
SHADE = os.path.join(VF, "assets", "shade.png")  # soft top/bottom darkening (RGBA)
TAIL_S = 0.6                 # hold the last scene a little after the voice ends

CFG = json.load(open(os.path.join(VF, "config", "team.json"), encoding="utf-8"))
TEAM = {m["id"]: m for m in CFG.get("team", [])}
THREADS = str(CFG.get("video", {}).get("encode_threads", 4))

MOTIONS = [
    # (zoom, x, y) zoompan expressions; D = scene frames
    ("1.0+0.16*on/{D}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),         # zoom in
    ("1.16-0.16*on/{D}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),        # zoom out
    ("1.14", "(iw-iw/zoom)*on/{D}", "ih/2-(ih/zoom/2)"),                 # pan right
    ("1.14", "iw/2-(iw/zoom/2)", "(ih-ih/zoom)*(1-on/{D})"),             # pan up
]


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                          "-of", "csv=p=0", path], capture_output=True, text=True, timeout=10)
    try:
        return float(out.stdout.strip() or 0)
    except ValueError:
        return 0.0


def esc(s):
    """Escape for an ffmpeg filter option value inside a filtergraph."""
    return (s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
             .replace(",", "\\,").replace("%", "\\%"))


def textfile(work, name, text):
    path = os.path.join(work, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return esc(path)


def word_groups(words, max_words=3, max_chars=18):
    """Group word timings into short caption chunks: [(text, start, end)]."""
    groups, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or len(" ".join(x["w"] for x in cur + [w])) > max_chars):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    out = []
    for i, g in enumerate(groups):
        start = g[0]["s"]
        end = groups[i + 1][0]["s"] if i + 1 < len(groups) else g[-1]["e"] + 0.25
        out.append((" ".join(x["w"] for x in g), start, end))
    return out


def overlays(scene, work, accent, speaker_name, headline, words, line_text, credit):
    f = []
    # (readability shade is overlaid in build_scene: soft top/bottom gradients)
    # brand + speaker badge
    f.append(f"drawbox=x=60:y=78:w=10:h=86:color=0x{accent}@1:t=fill")
    f.append(f"drawtext=fontfile={FONT_BOLD}:text='STRUJA':fontsize=50:fontcolor=white:"
             f"x=88:y=72:expansion=none")
    f.append(f"drawtext=fontfile={FONT_REG}:textfile={textfile(work, f'spk_{scene}.txt', speaker_name)}:"
             f"fontsize=32:fontcolor=white@0.9:x=90:y=134:expansion=none")
    # headline on the first scene
    if scene == 0 and headline:
        hl = textwrap.fill(headline.upper(), width=20)
        f.append(f"drawtext=fontfile={FONT_BOLD}:textfile={textfile(work, 'headline.txt', hl)}:"
                 f"fontsize=74:fontcolor=white:x=(w-text_w)/2:y=h*0.22:line_spacing=18:"
                 f"box=1:boxcolor=0x{accent}@0.92:boxborderw=28:expansion=none")
    # captions
    if words:
        for k, (txt, s, e) in enumerate(word_groups(words)):
            tf = textfile(work, f"cap_{scene}_{k}.txt", txt)
            f.append(f"drawtext=fontfile={FONT_BOLD}:textfile={tf}:fontsize=84:fontcolor=white:"
                     f"borderw=7:bordercolor=black:x=(w-text_w)/2:y=h*0.70:expansion=none:"
                     f"enable='between(t,{s:.3f},{e:.3f})'")
    else:
        tf = textfile(work, f"cap_{scene}.txt", textwrap.fill(line_text, width=24))
        f.append(f"drawtext=fontfile={FONT_BOLD}:textfile={tf}:fontsize=54:fontcolor=white:"
                 f"x=(w-text_w)/2:y=h*0.70:line_spacing=14:box=1:boxcolor=black@0.5:"
                 f"boxborderw=22:expansion=none")
    # photo credit (CC BY / BY-SA attribution) — small, bottom-left
    if credit:
        tf = textfile(work, f"credit_{scene}.txt", credit[:70])
        f.append(f"drawtext=fontfile={FONT_REG}:textfile={tf}:fontsize=22:"
                 f"fontcolor=white@0.7:x=40:y=h-70:expansion=none")
    return ",".join(f)


def progress_bar(accent, t0, total):
    """Filtergraph tail: a bar that grows across the WHOLE episode (drawbox
    cannot animate its width on this ffmpeg, so overlay a sliding colour bar)."""
    return (f"movie={SHADE},loop=-1:1:0,setpts=N/{FPS}/TB[shade];"
            f"[bg][shade]overlay=0:0:shortest=1,{{OV}}[v];"
            f"color=c=0x{accent}:s={W}x14:r={FPS}[bar];"
            f"[v][bar]overlay=x='-w+W*({t0:.3f}+t)/{total:.3f}':y=H-14:eval=frame:shortest=1[out]")


def build_scene(i, frames, img, accent, ov, seg_path, t0, total):
    dur = frames / FPS
    bar = progress_bar(accent, t0, total).replace("{OV}", ov)
    enc = ["-map", "[out]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           "-threads", THREADS, "-r", str(FPS), "-frames:v", str(frames), seg_path]
    if img:
        z, x, y = (e.format(D=frames) for e in MOTIONS[i % len(MOTIONS)])
        vf = (f"scale={PREP_W}:{PREP_H}:force_original_aspect_ratio=increase,"
              f"crop={PREP_W}:{PREP_H},setsar=1,"
              f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={W}x{H}:fps={FPS}[bg];{bar}")
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", img, "-filter_complex", "[0:v]" + vf] + enc
    else:
        src = (f"gradients=s={W}x{H}:d={dur:.3f}:r={FPS}:speed=0.05:"
               f"c0=0x{accent}:c1=0x10141f[bg];{bar}")
        cmd = ["ffmpeg", "-y", "-v", "error", "-filter_complex", src] + enc
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or not os.path.exists(seg_path):
        raise RuntimeError(f"scene {i} failed: {r.stderr[-400:]}")


class EditorAgent(Agent):
    name = "editor"

    def run(self):
        script_path = self.job.get_artifact("script") or self.job.path_in("script.json")
        track = self.job.get_artifact("track") or self.job.path_in("track.wav")
        timings_path = self.job.path_in("timings.json")
        for p, what in ((script_path, "script.json"), (track, "track.wav"),
                        (timings_path, "timings.json")):
            if not os.path.exists(p):
                raise RuntimeError(f"no {what} in job — run the earlier stages first")

        script = json.load(open(script_path, encoding="utf-8"))
        timings = json.load(open(timings_path, encoding="utf-8"))["lines"]
        speaker = script.get("speaker", "host")
        speaker_name = script.get("speaker_name", speaker)
        accent = TEAM.get(speaker, {}).get("color", "#e8482b").lstrip("#")
        headline = script.get("headline", "")

        broll = sorted(glob.glob(self.job.path_in("broll", "*.jpg")))
        credits = {}
        cpath = self.job.path_in("broll", "credits.json")
        if os.path.exists(cpath):
            for c in json.load(open(cpath, encoding="utf-8")):
                who = c.get("artist", "")
                credits[c["file"]] = (f"Foto: {who} / {c.get('license', '')}"
                                      if c.get("source") == "wikimedia-commons"
                                      else f"Foto: {c.get('source', '')}")

        audio_total = duration(track)
        total = audio_total + TAIL_S
        # global frame grid: scene i spans [start_i, start_{i+1})
        starts = [t["start"] for t in timings] + [total]
        frame_at = [round(s * FPS) for s in starts]
        frame_at[0] = 0

        seg_dir = self.job.path_in("segments")
        os.makedirs(seg_dir, exist_ok=True)
        for old in glob.glob(os.path.join(seg_dir, "*")):
            os.remove(old)

        seg_paths = []
        for i, t in enumerate(timings):
            frames = frame_at[i + 1] - frame_at[i]
            if frames <= 0:
                continue
            img = broll[i % len(broll)] if broll else None
            credit = credits.get(os.path.basename(img)) if img else None
            ov = overlays(i, seg_dir, accent, speaker_name, headline, t.get("words"),
                          t["text"], credit)
            seg = os.path.join(seg_dir, f"seg_{i:03d}.mp4")
            build_scene(i, frames, img, accent, ov, seg, frame_at[i] / FPS, frame_at[-1] / FPS)
            seg_paths.append(seg)
            self.log(f"scene {i}: {'photo ' + os.path.basename(img) if img else 'gradient'}, "
                     f"{frames / FPS:.2f}s")

        if not seg_paths:
            raise RuntimeError("no segments built")

        # all scenes share codec params -> lossless concat (no re-encode)
        list_path = os.path.join(seg_dir, "_concat.txt")
        with open(list_path, "w") as f:
            for p in seg_paths:
                f.write(f"file '{os.path.abspath(p)}'\n")
        video_only = self.job.path_in("video_noaudio.mp4")
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0",
                            "-i", list_path, "-c", "copy", video_only],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise RuntimeError(f"concat failed: {r.stderr[-300:]}")

        out = self.job.path_in("video.mp4")
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", video_only, "-i", track,
                            "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                            "-af", "apad", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                            "-t", f"{frame_at[-1] / FPS:.3f}", "-movflags", "+faststart", out],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or not os.path.exists(out):
            raise RuntimeError(f"mux failed: {r.stderr[-300:]}")

        dur = duration(out)
        size = os.path.getsize(out) / 1e6
        self.job.set_artifact("video", out)
        self.job.set("video_duration_s", round(dur, 2))
        self.log(f"video ready: {out} ({dur:.1f}s, {size:.1f} MB)")
        return f"video {dur:.1f}s, {size:.1f} MB, bg={'broll' if broll else 'gradient'}"


if __name__ == "__main__":
    from agents.base import EpisodeJob
    job = EpisodeJob.load_latest()
    ok = EditorAgent(job).execute()
    print(job.summary())
    sys.exit(0 if ok else 1)
