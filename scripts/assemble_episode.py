#!/usr/bin/env python3
"""
Episode assembler for the Struja channel.
Reads the dialogue JSON + per-line WAVs, generates a branded scene image per
line (speaker color, name card, caption), times each scene to its audio, and
composites everything into a 1080x1920 vertical MP4 with the stitched track.

Free + offline: programmatic gradient backgrounds, no external assets needed.
Usage:
    python3 assemble_episode.py [dialogue.json] [track.wav] [out.mp4]
"""
import glob
import json
import os
import subprocess
import sys
from PIL import Image, ImageDraw, ImageFont, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
VF = os.path.dirname(HERE)
CFG = json.load(open(os.path.join(VF, "config", "team.json"), encoding="utf-8"))
VID = CFG.get("video", {})
W = VID.get("width", 1080)
H = VID.get("height", 1920)
FPS = VID.get("fps", 30)
PAUSE_MS = CFG.get("tts", {}).get("pause_between_lines_ms", 350)

LINES_DIR = os.path.join(VF, "lines")
OUT_DIR = os.path.join(VF, "output", "episodes")
os.makedirs(OUT_DIR, exist_ok=True)

FONT_BOLD = "/usr/share/fonts/julietaula-montserrat-fonts/Montserrat-Bold.otf"
FONT_REG = "/usr/share/fonts/julietaula-montserrat-fonts/Montserrat-Regular.otf"
if not os.path.exists(FONT_REG):
    FONT_REG = FONT_BOLD
FONT_NOTO = None
for p in glob.glob("/usr/share/fonts/google-noto-sans*/NotoSans-Regular.ttf"):
    FONT_NOTO = p
    break


def load_font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def hex_to_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def darken(rgb, factor):
    return tuple(int(c * factor) for c in rgb)


def gradient_bg(color, w, h):
    """Vertical gradient: speaker color tint at top, near-black at bottom.
    Builds a 1px-wide gradient column and resizes (fast)."""
    top = darken(color, 0.55)
    bottom = darken(color, 0.12)
    col = Image.new("RGB", (1, h))
    px = col.load()
    for y in range(h):
        t = y / h
        r = int(top[0] + (bottom[0] - top[0]) * t)
        g = int(top[1] + (bottom[1] - top[1]) * t)
        b = int(top[2] + (bottom[2] - top[2]) * t)
        px[0, y] = (r, g, b)
    return col.resize((w, h), Image.BILINEAR)


def wrap_text(draw, text, font, max_width):
    words = text.split()
    lines = []
    cur = ""
    for wd in words:
        trial = (cur + " " + wd).strip()
        if draw.textlength(trial, font=font) <= max_width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    return lines


def make_scene(line, team_by_id, channel, index, total):
    color = hex_to_rgb(team_by_id.get(line["speaker"], {}).get("color", "#e8482b"))
    img = gradient_bg(color, W, H)
    draw = ImageDraw.Draw(img)

    # subtle vignette-ish overlay at bottom for caption legibility
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rectangle([0, int(H * 0.62), W, H], fill=(0, 0, 0, 110))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(img)

    # channel brand top-left
    f_brand = load_font(FONT_BOLD, 44)
    draw.text((60, 70), "STRUJA", font=f_brand, fill=(255, 255, 255, 255))
    f_tag = load_font(FONT_REG, 26)
    draw.text((60, 128), channel.get("tagline", ""), font=f_tag, fill=(255, 255, 255, 180))

    # progress dots top-right
    f_dot = load_font(FONT_REG, 24)
    draw.text((W - 60 - 20 * total, 80), " ".join("●" if i == index else "○" for i in range(total)),
              font=f_dot, fill=(255, 255, 255, 150))

    # speaker name card (lower third)
    member = team_by_id.get(line["speaker"], {})
    name = member.get("name", line["speaker"])
    role = member.get("role", "")
    card_y = int(H * 0.66)
    # accent bar
    draw.rectangle([60, card_y, 76, card_y + 120], fill=color)
    f_name = load_font(FONT_BOLD, 52)
    draw.text((100, card_y), name.upper(), font=f_name, fill=(255, 255, 255, 255))
    f_role = load_font(FONT_REG, 28)
    if role:
        draw.text((100, card_y + 66), role[:48], font=f_role, fill=(255, 255, 255, 170))

    # caption (the spoken text), large, wrapped
    f_cap = load_font(FONT_BOLD, 56)
    cap_lines = wrap_text(draw, line["text"], f_cap, W - 140)
    cap_y = int(H * 0.80)
    for ln in cap_lines:
        draw.text((70, cap_y), ln, font=f_cap, fill=(255, 255, 255, 255))
        cap_y += 70

    return img


def wav_duration(path):
    out = subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                          "-of", "csv=p=0", path], capture_output=True, text=True, timeout=10)
    try:
        return float(out.stdout.strip() or 0)
    except ValueError:
        return 0.0


def main():
    dialogue_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(VF, "output", "scripts", "latest_dialogue.json")
    track_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(VF, "output", "episodes", "latest_track.wav")
    out_path = sys.argv[3] if len(sys.argv) > 3 else os.path.join(VF, "output", "episodes", "latest_episode.mp4")

    data = json.load(open(dialogue_path, encoding="utf-8"))
    lines = data["lines"]
    team = {t["id"]: t for t in CFG["team"]}
    channel = CFG.get("channel", {})

    # locate each line's WAV and duration
    scene_specs = []
    for i, line in enumerate(lines):
        matches = glob.glob(os.path.join(LINES_DIR, f"line_{i:03d}_*.wav"))
        if not matches:
            print(f"  [warn] no WAV for line {i}, skipping scene")
            continue
        wav = matches[0]
        dur = wav_duration(wav)
        scene_specs.append((line, wav, dur))

    if not scene_specs:
        print("No line audio found. Run render_voice.py first.", file=sys.stderr)
        sys.exit(1)

    # generate scene images
    scenes_dir = os.path.join(VF, "output", "scenes")
    os.makedirs(scenes_dir, exist_ok=True)
    scene_paths = []
    for i, (line, wav, dur) in enumerate(scene_specs):
        img = make_scene(line, team, channel, i, len(scene_specs))
        sp = os.path.join(scenes_dir, f"scene_{i:03d}.png")
        img.save(sp)
        scene_paths.append((sp, dur + (PAUSE_MS / 1000.0 if i < len(scene_specs) - 1 else 0)))
    print(f"Generated {len(scene_paths)} scenes.")

    # build video: concat scenes timed to durations, then mux audio track
    # use concat demuxer with per-file duration
    list_path = os.path.join(VF, "output", "scenes", "_concat.txt")
    with open(list_path, "w") as f:
        for sp, dur in scene_paths:
            f.write(f"file '{sp}'\n")
            f.write(f"duration {dur:.3f}\n")
        # repeat last file (concat demuxer needs it)
        f.write(f"file '{scene_paths[-1][0]}'\n")

    silent_video = os.path.join(VF, "output", "episodes", "_video_only.mp4")
    subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_path,
        "-vf", f"scale={W}:{H},format=yuv420p", "-r", str(FPS),
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        silent_video,
    ], capture_output=True, timeout=300)

    if not os.path.exists(silent_video):
        print("Video build failed.", file=sys.stderr)
        sys.exit(2)

    # mux audio
    subprocess.run([
        "ffmpeg", "-y", "-i", silent_video, "-i", track_path,
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
        "-shortest", out_path,
    ], capture_output=True, timeout=120)

    if os.path.exists(out_path):
        dur = wav_duration(out_path)
        size = os.path.getsize(out_path)
        print(f"\nEpisode video: {out_path}")
        print(f"  duration ~{dur:.1f}s, size {size/1e6:.1f} MB, {W}x{H}")
    else:
        print("Mux failed.", file=sys.stderr)
        sys.exit(3)


if __name__ == "__main__":
    main()
