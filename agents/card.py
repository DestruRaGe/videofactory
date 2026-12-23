#!/usr/bin/env python3
"""
CARD agent — owns the headline-image-card output (the "news card" format).

Some days the channel posts a static headline card instead of (or alongside) a
video: a 1080x1350 (4:5) JPG with the best b-roll photo, a dark shade, the
STRUJA brand, the speaker badge, the headline, and the photo credit.

Reads:  <job>/script.json (headline, speaker), <job>/broll/*.jpg + credits.json
Writes: <job>/card.jpg  (+ card.png)

Soft stage: needs only the writer + visuals stages (no audio/video), so a card
day is fast (~1 min). Run with `./run_episode.sh --card`.
"""
import glob
import json
import os
import textwrap

from PIL import Image, ImageDraw, ImageEnhance, ImageFont

from agents.base import Agent, VF

FONT_BOLD = "/usr/share/fonts/julietaula-montserrat-fonts/Montserrat-Bold.otf"
FONT_REG = "/usr/share/fonts/julietaula-montserrat-fonts/Montserrat-Regular.otf"
SHADE = os.path.join(VF, "assets", "shade.png")

CARD_W, CARD_H = 1080, 1350  # 4:5 — Instagram/FB feed standard

CFG = json.load(open(os.path.join(VF, "config", "team.json"), encoding="utf-8"))
TEAM = {m["id"]: m for m in CFG.get("team", [])}


def hex_to_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def cover_crop(img, w, h):
    """Scale to cover w×h, then centre-crop (never stretched)."""
    iw, ih = img.size
    scale = max(w / iw, h / ih)
    img = img.resize((max(w, int(iw * scale)), max(h, int(ih * scale))), Image.LANCZOS)
    iw, ih = img.size
    left, top = (iw - w) // 2, (ih - h) // 2
    return img.crop((left, top, left + w, top + h))


def wrap(draw, text, font, max_width):
    words, lines, cur = text.split(), [], ""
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


def draw_headline_block(img, draw, headline, accent_rgb):
    """Large wrapped headline with an accent-coloured box, centred."""
    f = ImageFont.truetype(FONT_BOLD, 88)
    max_w = CARD_W - 160
    lines = wrap(draw, headline.upper(), f, max_w)
    line_h = 104
    pad_x, pad_y = 40, 34
    # measure
    widths = [draw.textlength(ln, font=f) for ln in lines]
    block_w = int(max(widths)) + pad_x * 2
    block_h = len(lines) * line_h + pad_y * 2
    bx = (CARD_W - block_w) // 2
    by = int(CARD_H * 0.40)
    # accent box
    draw.rounded_rectangle([bx, by, bx + block_w, by + block_h],
                           radius=18, fill=accent_rgb + (235,))
    # text
    ty = by + pad_y
    for ln in lines:
        lw = draw.textlength(ln, font=f)
        draw.text(((CARD_W - lw) // 2, ty), ln, font=f, fill=(255, 255, 255))
        ty += line_h
    return by + block_h  # bottom of the block (for optional sub-line)


class CardAgent(Agent):
    name = "card"

    def run(self):
        script_path = self.job.get_artifact("script") or self.job.path_in("script.json")
        if not os.path.exists(script_path):
            raise RuntimeError("no script.json in job — run the writer first")
        script = json.load(open(script_path, encoding="utf-8"))
        headline = script.get("headline") or script.get("story_title", "")[:70]
        speaker = script.get("speaker", "host")
        speaker_name = script.get("speaker_name", speaker)
        accent = TEAM.get(speaker, {}).get("color", "#e8482b").lstrip("#")
        accent_rgb = hex_to_rgb(accent)

        broll = sorted(glob.glob(self.job.path_in("broll", "*.jpg")))
        if not broll:
            raise RuntimeError("no b-roll photos — run the visuals stage first")

        # pick the photo: prefer the first (story-specific query ranks first)
        photo_path = broll[0]
        credit = ""
        cpath = self.job.path_in("broll", "credits.json")
        if os.path.exists(cpath):
            for c in json.load(open(cpath, encoding="utf-8")):
                if c.get("file") == os.path.basename(photo_path):
                    credit = (f"Foto: {c.get('artist', '')} / {c.get('license', '')}"
                              if c.get("source") == "wikimedia-commons"
                              else f"Foto: {c.get('source', '')}")
                    break

        # build the card
        img = cover_crop(Image.open(photo_path).convert("RGB"), CARD_W, CARD_H)
        img = ImageEnhance.Brightness(img).enhance(0.52)  # darken for legibility
        # top/bottom shade
        if os.path.exists(SHADE):
            shade = Image.open(SHADE).convert("RGBA").resize((CARD_W, CARD_H))
            img = Image.alpha_composite(img.convert("RGBA"), shade).convert("RGB")
        draw = ImageDraw.Draw(img)

        # brand: accent bar + STRUJA + speaker name
        draw.rectangle([60, 66, 72, 150], fill=accent_rgb)
        draw.text((92, 60), "STRUJA", font=ImageFont.truetype(FONT_BOLD, 50), fill=(255, 255, 255))
        draw.text((94, 122), speaker_name,
                  font=ImageFont.truetype(FONT_REG, 30), fill=(255, 255, 255, 225))

        # headline block
        draw_headline_block(img, draw, headline, accent_rgb)

        # tagline under the headline
        tag = CFG.get("channel", {}).get("tagline", "")
        if tag:
            ft = ImageFont.truetype(FONT_REG, 30)
            tw = draw.textlength(tag, font=ft)
            draw.text(((CARD_W - tw) // 2, int(CARD_H * 0.40) + 380), tag,
                      font=ft, fill=(255, 255, 255, 200))

        # photo credit (bottom-left)
        if credit:
            draw.text((40, CARD_H - 56), credit[:80],
                      font=ImageFont.truetype(FONT_REG, 22), fill=(255, 255, 255, 175))

        # progress-style accent bar at the very bottom
        draw.rectangle([0, CARD_H - 12, CARD_W, CARD_H], fill=accent_rgb)

        out_jpg = self.job.path_in("card.jpg")
        img.save(out_jpg, "JPEG", quality=92)
        out_png = self.job.path_in("card.png")
        img.save(out_png)

        self.job.set_artifact("card", out_jpg)
        self.job.set("card_headline", headline)
        self.log(f"card ready: {out_jpg} ({CARD_W}x{CARD_H})")
        return f"card.jpg ({headline[:40]})"


if __name__ == "__main__":
    from agents.base import EpisodeJob
    job = EpisodeJob.load_latest()
    ok = CardAgent(job).execute()
    print(job.summary())
    raise SystemExit(0 if ok else 1)
