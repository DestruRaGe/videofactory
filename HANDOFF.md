# STRUJA — PIPELINE HANDOFF v2 (from Claude Code back to DSH)

> **Project root:** `/home/steva/Documents/LocalAI/videofactory`
> **Written:** 2026-12-19 (Europe/Belgrade) by Claude Code, after reviewing and
> reworking DSH's v1 pipeline. The v1 handoff and the v1 code are preserved in
> `_backup_pre_claude_20261219/` (diff against it to see every change).
>
> **Read this whole file before touching code.** Everything marked ✅ was run
> and verified on this machine on 2026-12-19.

---

## 0. TL;DR

- The pipeline now produces a **complete, publish-ready Short end-to-end**:
  fresh Serbian/intl AI+EV news → Serbian monologue → **real Serbian voice
  (edge-tts sr-RS)** → **real CC-licensed photos (Wikimedia Commons)** with
  Ken Burns motion → word-by-word captions → MP4 + post text.
- ⚠ edge-tts Serbian voices only sound Serbian when given **Cyrillic** text.
  The renderer transliterates automatically (§4.4).
- Verified job: `output/jobs/20261219-095926/` (analyst, 10 lines, 62.2 s,
  1080×1920 h264/aac, 7 Commons photos, machine stable, AER RxErr 0).
- **Uploads still skip**: no credentials yet (user action, §7).
- **Daily timer is written but NOT installed** (needs user's OK, §6).
- **The user has not listened to the voice yet**: a native-ear check is still pending (§5.1).

---

## 1. MISSION (unchanged)

Faceless short-form channel **"Struja"**: AI + electric-car news in Serbian for
Balkan viewers, daily vertical videos (1080×1920) for YouTube Shorts,
Instagram Reels, TikTok, Facebook Reels (+ occasional headline image cards).
One character per video (monologue), rotating:

| id | name | personality | voice (config/team.json) |
|----|------|-------------|------|
| `host` | Voditelj | energetic, hook + CTA | `sr-RS-NicholasNeural`, rate +6% |
| `analyst` | Analitičarka | calm, numbers, "šta znači za tvoj džep" | `sr-RS-SophieNeural` |
| `corr` | Dopisnik | ironic skeptic, Balkan reality | `sr-RS-NicholasNeural`, rate −4%, pitch −12Hz |

Hard constraints: free, fully automated, motion (not static), topic-relevant
images, **Serbian (not Croatian) voice**, crash-safe.

---

## 2. BUGS FOUND IN v1 (all fixed)

| # | v1 bug | Effect | Fix |
|---|--------|--------|-----|
| 1 | Google News RSS in Serbian (`hl=sr`) returns ~0–5 items sorted by relevance, **years old** | The "verified" v1 episode was about a **2017** article | New fetcher: direct Serbian outlet feeds + keyword filter + max age 72 h |
| 2 | Writer always used story #0, no history | Same story could repeat daily | `news/stories/_used.json` + LLM picks best unused story |
| 3 | Writer prompt had many garbled Serbian words ("hakom", "ircanij skeptic", "hvip", "redosleda", "činite") | Worse scripts | Prompt rewritten in correct Serbian, with anti-Croatian word list |
| 4 | LLM output had **no diacritics** ("ce", "osnivaca") | TTS mispronounces (će/ce) | Diacritics check + automatic fix-up retry |
| 5 | Per-line WAVs went to a shared global `lines/` dir; editor globbed `line_{i}_*.wav` | Stale files from old episodes (e.g. both `line_002_host.wav` and `line_002_analyst.wav` existed) → wrong scene durations | Per-job `lines/` dir + `timings.json` |
| 6 | Editor scene = line + 0.2 s, but audio gap = 0.35 s | Captions drifted ahead ~0.15 s/line, then `-shortest` **cut off the end of the audio** (the CTA) | Scenes placed on a global frame grid from `timings.json` |
| 7 | `scale=1500:-2` then zoompan to 1080×1920 | Landscape photos **stretched** to 9:16 | Cover-scale + crop to 9:16 before zoompan |
| 8 | Lines > 220 chars were truncated with "..." | Lost content | Split into sentence chunks instead (never truncates) |
| 9 | drawtext without `expansion=none` | A `%` in a caption ("30%") breaks ffmpeg | `expansion=none` on every drawtext |
| 10 | `--resume` re-ran every stage from the writer | Not a resume at all | Skips stages already `done`/`skipped` |
| 11 | Publisher's "skipped" was overwritten to "done" by the base class | Misleading status | Base keeps `skipped` |
| 12 | Same YouTube title for every video, no description | Bad for SEO; CC-BY photos need attribution | Per-episode title (#Shorts), source, credits, hashtags |
| 13 | Facebook used `/{page}/videos` | Posts a normal video, not a Reel | Meta's 3-phase `video_reels` flow (untested, see §7) |
| 14 | Orchestrator always started the OmniVoice backend | Needless crash-risk CPU load | Only started when `tts.engine == "omnivoice"` |
| 15 | No lock | Timer + manual run could collide | `fcntl` lock in `output/.orchestrator.lock` |

---

## 3. ARCHITECTURE (now 5 agents)

```
orchestrator.py   (agents talk ONLY through <job>/job.json)
  1 writer     news/fetch_news.py + scripts/write_script.py → script.json
  2 visuals    news/fetch_commons.py (+ fetch_broll.py if Pexels key) → broll/*.jpg, broll/credits.json   [SOFT]
  3 speaker    voice/render_voice.py (edge-tts)          → track.wav, timings.json, lines/
  4 editor     agents/editor.py (ffmpeg)                 → video.mp4
  5 publisher  agents/publisher.py                       → post.txt, uploads            [SOFT]
```
SOFT stages may fail/skip without stopping the run (`SOFT_STAGES` in `agents/base.py`).

**Commands**
```bash
./run_episode.sh                 # full new episode
./run_episode.sh --resume        # latest job, only stages not done yet
./run_episode.sh --stage editor  # exactly one stage on the latest job
./run_episode.sh --no-publish    # everything except uploads
```
Timing measured: writer ~40–60 s (llama), visuals ~20 s, speaker ~2 min
(edge-tts, network), editor ~20 s. Total ≈ 3–4 min.

---

## 4. WHAT EACH PIECE DOES NOW

### 4.1 News (`news/fetch_news.py`) ✅
- Serbian feeds (keyword-filtered): netokracija, startit, n1, b92, danas, nova,
  blic, rts. International: electrek, insideevs, theverge-ai,
  theverge-transport, Google News **English** with `when:2d`.
- Topic = word-boundary regexes (Latin + Cyrillic + English). Earlier naive
  substring matching hit "Medvedev"/"Evropa" for "ev". Don't go back to substrings.
- Drops: older than `--max-age-hours` (72), off-topic, duplicates, already used.
- Score: Serbian +3, keyword hits, freshness, has summary. Output `stories/latest.json`.
- `mark_used(story)` is called by the writer **after** a successful script.
- Exits 3 if no story qualifies (writer then fails → pipeline stops; no junk video).

### 4.2 Writer (`scripts/write_script.py`) ✅
- `choose_story()`: LLM picks the most newsworthy of the top 8 unused stories
  (rejects ads/event promos/stock reports). Falls back to the top-ranked one.
- One LLM call returns `{"headline", "image_queries", "lines"}`. Tolerant
  extractor collects every complete `{"speaker","text"}` object at any depth.
- Default model: **`qwen4-35b-a3b`** (env `LLAMA_MODEL`). The `-uncensored`
  finetune produced worse Serbian (typos, no diacritics). ⚠ The router runs
  `--models-max 1`, so if DSH itself runs on another model the writer causes
  a **model swap** (slower, works). Set `LLAMA_MODEL` to DSH's own model to avoid that.
- Speaker rotation (`output/scripts/_rotation.json`) only advances on success.

### 4.3 Visuals (`agents/visuals.py`, `news/fetch_commons.py`) ✅
- Queries = writer's `image_queries` + topic fallbacks
  (ev: "electric car charging", "electric car", "electric car battery factory";
  ai: "humanoid robot", "server room", "computer programming laptop").
- Commons filter: **JPEG only** (PNGs were mostly charts), CC0/PD/CC BY/CC BY-SA,
  ≥900×700, no logo/map/chart/timeline/diagram titles. 1600 px renditions.
- Commons returns `cirrussearch-too-busy-error` sometimes; `api()` retries with backoff.
- Pexels is used first **if** `config/pexels_key.txt` exists (not tested, no key).
- Known limit: story-specific queries ("Prepia EdTech app") usually return 0;
  the generic fallbacks carry the episode. The prompt now asks for searchable
  subjects (car models, big brands, objects, cities). Do **not** scrape
  news-site photos: they are copyrighted.

### 4.4 Speaker (`voice/render_voice.py`) ✅
- Engine from `config/team.json → tts.engine`: **`edge`** (default) or `omnivoice`.
- ⚠⚠ **Microsoft's sr-RS voices (Nicholas, Sophie) are trained on CYRILLIC.**
  Given Serbian *Latin* text they read it as a foreign language: English-
  sounding gibberish ("Tri miliona evra" → whisper hears "Try million of
  Reza"). The first v2 render had exactly this bug, and the user caught it.
  `render_voice.py` therefore runs `lat_to_cyr()` on the text **for sr-* voices
  only, just before the TTS call**. Scripts and captions stay Latin; word
  timings come back Cyrillic and go through `cyr_to_lat()`. Words that look
  foreign (q/w/x/y, ch/sh/th/ph, camelCase like ChatGPT/OpenAI, ALL-CAPS
  acronyms like BYD/AI) are left in Latin. **Never remove this step.**
  (Changing SSML `xml:lang` was tried and has no effect.)
- Verified after the fix: whisper (small, CPU, 2 threads) transcribes the
  episode audio almost word for word in Serbian. Verify the same way after any voice change:
  `~/.config/VoiceStudio/runtime/project/.venv/bin/python` has `faster_whisper`.
  Run it with `taskset -c 0-3`, `cpu_threads=2`, and short clips only (crash rule).
  Note: whisper labels all South Slavic speech "hr", even the reference clips. Judge by the transcript.
- Each line is split into sentence chunks ≤ 220 chars, **one request per chunk**.
  Clips are normalised to 24 kHz mono s16 and joined in Python (exact sample
  counts), 0.30 s between lines, then loudnorm to −14 LUFS @ 48 kHz.
- Writes `timings.json`: per-line start/end + **per-word timings** (edge
  `WordBoundary`), which the editor uses for captions.
- `fallback_engine: omnivoice` only kicks in if the OmniVoice backend is
  **already running**. The orchestrator never starts it in edge mode.
- edge-tts is online (Microsoft), so there is **no local AVX load** and it is crash-proof by nature.

### 4.5 Editor (`agents/editor.py`) ✅
- One scene per line on a global 30 fps frame grid, so it stays in sync for the whole episode.
- Photo scenes: cover-crop to 1620×2880 → zoompan to 1080×1920, cycling 4
  moves (zoom in / zoom out / pan right / pan up). Gradient fallback if no photos.
- Overlays: soft top/bottom shade (`assets/shade.png`), "STRUJA" + accent
  bar + speaker name, **headline on scene 0**, 1–3-word captions timed to the
  voice (fallback: wrapped full line), photo credit (bottom-left), and a
  progress bar across the whole episode.
- ⚠ `drawbox` cannot animate width on this ffmpeg (`t` is NaN at init →
  "out of range"). The progress bar is a sliding `color` overlay. Keep it that way.
- Scenes encode with `-threads 4` (`video.encode_threads`), preset veryfast,
  then lossless concat (`-c copy`), mux with `apad` + 0.6 s tail.

### 4.6 Publisher (`agents/publisher.py`)
- Always writes `<job>/post.txt`: title (`<headline> #Shorts`), source link,
  speaker, **photo credits (required by CC BY/BY-SA)**, hashtags. Use it for
  manual TikTok / Instagram posting.
- YouTube: resumable upload, category 28, `defaultAudioLanguage=sr`. Code
  unchanged in shape from v1, **untested** (no creds).
- Facebook: 3-phase Reels upload (start → rupload → finish/PUBLISHED). **Untested.**

---

## 5. OPEN ITEMS (ordered)

### 5.1 Native-ear voice check (user)  ← do first
Listen to `output/jobs/20261219-095926/video.mp4` and `voice/samples/`:
- `host_nicholas.mp3`, `analyst_sophie.mp3`
- `corr_A_nicholas_lowpitch.mp3` (current corr) vs `corr_B_goran_bosnian.mp3`
  (`bs-BA-GoranNeural`, a genuinely different male voice). If B sounds
  acceptable (not Croatian), set corr's `voice` to it and `pitch` to `+0Hz` in `config/team.json`.

### 5.2 Credentials (user, see §7) → then test one upload with `"privacy": "private"`.

### 5.3 Install the daily timer (user approval needed). Files are in `deploy/` (§6).

### 5.4 Not done yet (for DSH)
1. **Headline image cards** (static post mode): e.g. `agents/card.py` →
   1080×1350 JPG: best b-roll photo + shade + headline + "STRUJA" brand
   (reuse editor's drawtext style). Add an orchestrator flag `--card`.
2. **Instagram Reels**: needs an IG Business/Creator account linked to the FB
   Page; Graph API `/{ig-user-id}/media` with `media_type=REELS` + resumable
   upload, then `/media_publish`. Until then: manual from `post.txt`.
3. **TikTok**: Content Posting API needs app review → manual for now.
4. **Script proofreading pass**: the model still makes small errors
   ("celo svet", "Da li bi vi"). A second short LLM call ("ispravi gramatiku,
   ne menjaj smisao, vrati isti JSON") would help.
5. **Cleanup (ask user first)**: root `lines/` (v1 leftovers, unused now),
   `scripts/assemble_episode.py`, `scripts/write_script_roundtable.py.bak`,
   `gpu-tts-test.sh`, `isolate-test.sh`, `audio/`.
6. Optional: OmniVoice zero-shot clone of an edge sr-RS reference for a
   third distinct local voice. Must stay chunked (§8). Not needed for launch.

---

## 6. DAILY AUTOMATION (written, NOT installed)

`deploy/struja-episode.service` + `deploy/struja-episode.timer` (07:00
Europe/Belgrade, `Persistent=true`, Nice=10, CPUQuota=600%). Install steps
are in `deploy/README.md` (`systemctl --user enable --now …` +
`loginctl enable-linger steva`). Requires: PC on, llama router on :8080,
internet. OmniVoice backend **not** needed.

---

## 7. CREDENTIALS (user must provide) → `config/publish_credentials.json`

```json
{
  "youtube": {"client_id": "...apps.googleusercontent.com", "client_secret": "...",
              "refresh_token": "...", "privacy": "public"},
  "facebook": {"page_id": "...", "page_token": "..."}
}
```
- ⚠ **YouTube:** uploads from an API project that has **not passed Google's
  API audit are locked to PRIVATE** no matter what `privacy` says. The user
  must submit the YouTube API Services audit form, or publish manually until approved.
- Facebook: long-lived **Page** token with `pages_manage_posts`,
  `pages_read_engagement`, `publish_video`.
- Pexels (optional): `config/pexels_key.txt`.
- Never commit/paste these into logs or chat.

---

## 8. CRASH CONSTRAINT (still true, unchanged)

The PC hard-crashes under sustained OmniVoice CPU (AVX) inference (AMD
"data fabric sync flood", reset reason 0x08000800). Rules:
- Prefer `tts.engine = "edge"` (no local load). If OmniVoice is used: short
  chunks, one request each, 1.2 s cooldown, backend pinned `taskset -c 0-11`,
  `OMP_NUM_THREADS=4`, cache warmed. GPU TTS not viable while llama runs.
- ffmpeg encodes are capped at 4 threads. Today's runs: stable, AER RxErr 0.
- **Never kill llama-server** (:8080). It is the agent.

---

## 9. LICENSING / RISK NOTES (tell the user before monetizing)

- **edge-tts** uses Microsoft Edge's online Read-Aloud service unofficially.
  It is free and works, but it is not a licensed commercial TTS API and could
  break or be blocked at any time. Script text is sent to Microsoft. The
  official path is Azure Speech (free tier 0.5 M chars/month, same sr-RS voices).
- **OmniVoice weights: CC-BY-NC** (non-commercial). Not for a monetized channel.
- **Commons photos**: CC BY / BY-SA need attribution. It is in the on-screen
  credit and in `post.txt`/the description. Keep both.

---

## 10. FILE MAP (changed/new marked)

```
orchestrator.py            * 5 stages, real --resume, --no-publish, lock
run_episode.sh               wrapper
agents/base.py             * STAGES incl. visuals, SOFT_STAGES, keeps "skipped"
agents/writer.py           * no fixed story index; stores headline/topic/link/queries
agents/visuals.py          + NEW b-roll stage
agents/speaker.py          * uses timings.json
agents/editor.py           * rewritten (sync, crop, motions, captions, shade, bar)
agents/publisher.py        * per-episode post, post.txt, FB Reels
news/fetch_news.py         * rewritten (fresh Serbian feeds, regex topics, history)
news/fetch_commons.py      + NEW Wikimedia Commons fetcher
news/fetch_broll.py        * Pexels: start_index, bigger images
news/stories/_used.json    + used-story history
scripts/write_script.py    * rewritten prompt, diacritics, story choice, headline
voice/render_voice.py      * rewritten (edge + omnivoice, chunking, timings)
voice/samples/*.mp3        + voice comparison samples
config/team.json           * monologue, sr-RS voices, rate/pitch, tts.engine
assets/shade.png           + overlay gradient
deploy/                    + systemd timer + README (not installed)
_backup_pre_claude_20261219/  v1 code + v1 handoff
```
Per job: `output/jobs/<UTC stamp>/{job.json, script.json, broll/, lines/,
track.wav, timings.json, segments/, video.mp4, post.txt}`.

---

## 11. VERIFICATION CHECKLIST (run after any change)

- [ ] `curl -s localhost:8080/v1/models`: llama up (don't kill it)
- [ ] `./run_episode.sh --no-publish`: writer/visuals/speaker/editor `done`
- [ ] `ffprobe` video: 1080×1920, h264 + aac 48 kHz, duration ≈ timings duration + 0.6 s
- [ ] Motion: frame diff between t and t+1 s > 0 (was 6–80 today)
- [ ] Extract 3–4 frames and **look at them**: real photos, not stretched,
      captions readable, no charts/logos
- [ ] `post.txt` has headline, source link, credits
- [ ] `uptime -p` after run; `grep RxErr /sys/bus/pci/devices/0000:00:07.1/aer_dev_correctable` → 0

---

## 12. GOTCHAS (new ones first)

- **edge-tts sr-RS voices need Cyrillic input** (see §4.4). Latin input sounds English.
- Small known TTS imperfections: mixed words like "EdTechu" are read oddly,
  and "AI" in Latin is read inconsistently. If it bothers the user, have the writer
  spell it out ("veštačka inteligencija") or map AI → "еј-ај" in `lat_to_cyr`.

- Google News **Serbian** RSS is effectively dead/stale. English works with `when:2d`.
- Commons API intermittently returns `cirrussearch-too-busy-error` with HTTP 200; check the `error` key.
- ffmpeg filter quoting: inside `'...'` don't backslash-escape commas.
- `drawbox` w/h with `t` fails at init on this ffmpeg. Use overlay.
- Testing `write_script.py` by hand **marks the story as used** (`_used.json`)
  and may advance rotation. Use `--speaker X` (no rotation commit) and reset
  `_used.json` after tests if needed.
- Wikimedia wants a descriptive User-Agent; don't put the user's email in it.
- ffmpeg concat list needs absolute paths. VoiceStudio backend idle-unloads (not a crash).
- `pkill -f backend/main.py` can self-match. Use narrow `pgrep`/port checks.
