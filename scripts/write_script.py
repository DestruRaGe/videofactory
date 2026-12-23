#!/usr/bin/env python3
"""
Script writer for the Struja channel — MONOLOGUE mode.
Each episode is ONE character speaking (host / analyst / corr), in that
character's voice and personality. Produces a line list for chunked TTS plus
English image-search queries for the b-roll (visuals) stage.

Uses the local llama-server (OpenAI-compatible). A hand-written script can be
supplied with --input.

Usage:
    python3 write_script.py                    # rotate character, best unused story
    python3 write_script.py --speaker host     # force a character
    python3 write_script.py --story-index 2    # pick a specific story
    python3 write_script.py --input my.json    # use provided script
"""
import argparse
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
VF = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(VF, "news"))
from fetch_news import load_used, mark_used, story_key  # noqa: E402

STORIES = os.path.join(VF, "news", "stories", "latest.json")
OUT_DIR = os.path.join(VF, "output", "scripts")
TEAM_FILE = os.path.join(VF, "config", "team.json")
LLAMA = os.environ.get("LLAMA_URL", "http://localhost:8080")
# The plain model writes noticeably better Serbian than the "uncensored" finetunes.
MODEL = os.environ.get("LLAMA_MODEL", "qwen4-35b-a3b")
ROTATION_FILE = os.path.join(OUT_DIR, "_rotation.json")
ORDER = ["host", "analyst", "corr"]

# Personality prompts (Serbian). Names/voices live in config/team.json.
PERSONAS = {
    "host": {
        "voice": "energičan i direktan; otvara jakom udicom, zatvara pozivom na akciju",
        "style": "kratke, udarne rečenice, ton voditelja vesti koji vodi priču",
        "gender": "m",
    },
    "analyst": {
        "voice": "mirna i precizna; brojevi, specifikacije i 'šta to znači za tvoj džep'",
        "style": "činjenice, cene, poređenja; objasni računicu jednostavno",
        "gender": "f",
    },
    "corr": {
        "voice": "ironičan skeptik; prizemljuje priču u balkansku realnost "
                 "(naše cene, naši putevi, naše zime, naša mreža punjača)",
        "style": "sumnjičavo proverava hajp: 'da li bi to prošlo kod nas?'",
        "gender": "m",
    },
}


def team_names():
    try:
        team = json.load(open(TEAM_FILE, encoding="utf-8"))["team"]
        return {m["id"]: m["name"] for m in team}
    except Exception:
        return {"host": "Voditelj", "analyst": "Analitičarka", "corr": "Dopisnik"}


SYSTEM_PROMPT = """Ti si scenarista za srpski YouTube/TikTok kanal "Struja" o veštačkoj inteligenciji i električnim automobilima, za publiku sa Balkana.

Svaki video je MONOLOG — govori JEDNA osoba. Ne pišeš razgovor.

Struktura (8 do 11 replika, svaka 1-2 kratke rečenice, najviše ~20 reči):
1. Udica (1 replika) — odmah uhvati pažnju
2. Kontekst (2-3 replike) — šta se desilo i zašto je bitno
3. Suština (2-3 replike) — brojke, specifikacije, značenje (u stilu te osobe)
4. Prizemljenje (2 replike) — balkanska perspektiva i realnost
5. Zaključak + poziv (1 replika) — poruka i poziv da komentarišu i zaprate kanal

PRAVILA:
- Pravilan srpski jezik (ekavica, latinica), razgovorno i prirodno.
- OBAVEZNO piši sa dijakriticima: č, ć, š, ž, đ (npr. "će", "šta", "možeš", "članak"). Tekst bez kvačica je NEISPRAVAN jer ga govorni sintetizator pogrešno izgovara. NE hrvatski: "hiljada" ne "tisuća", "voz" ne "vlak", "tačno" ne "točno", "nedelja" ne "tjedan", "bezbednost" ne "sigurnost".
- Ako je vest na engleskom, prepričaj je na srpskom.
- Koristi samo činjenice iz naslova i sadržaja. NE izmišljaj brojke, datume ni citate.
- Brojeve piši onako kako se izgovaraju kad je to prirodno (npr. "trideset odsto").
- Bez emotikona, heštegova i navodnika unutar teksta.
- Bez skraćenica koje TTS ne ume da pročita; "AI" je u redu.

Dodatno, daj 3 KRATKA upita na ENGLESKOM (2-4 reči) za pretragu BESPLATNIH foto-baza (Wikimedia Commons, Pexels) koji vizuelno prate priču. Upiti moraju biti opšti, fotografisani predmeti/mesta koji sigurno postoje u foto-bazama: poznati modeli automobila i velike marke ("Tesla Model Y", "BYD Seal", "Nvidia GPU"), predmeti ("EV charging station", "humanoid robot", "smartphone app"), gradovi ("Belgrade"). NE imena malih firmi, aplikacija ili nepoznatih ljudi.

Daj i "headline": kratak, udarni naslov na srpskom (najviše 7 reči, sa dijakriticima) za ekran i za naslov videa.

Izdaj ISKLJUČIVO JSON, bez drugog teksta:
{"headline": "...", "image_queries": ["...", "...", "..."], "lines": [{"speaker": "<id>", "text": "..."}, ...]}"""


def http_post_json(url, payload, timeout=300):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def extract_lines(text):
    """Collect every complete {"speaker","text"} object at any nesting depth.
    Survives truncation (a cut-off final object is simply dropped)."""
    text = re.sub(r"```(?:json)?", "", text)
    out, stack = [], []
    in_str = esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            stack.append(i)
        elif ch == "}" and stack:
            start = stack.pop()
            try:
                obj = json.loads(text[start:i + 1])
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and "speaker" in obj and "text" in obj:
                out.append(obj)
    return out or None


def has_diacritics(lines):
    """Serbian Latin text of 8+ lines practically always contains č/ć/š/ž/đ."""
    text = " ".join(l.get("text", "") for l in lines)
    return len(re.findall(r"[čćšžđČĆŠŽĐ]", text)) >= max(3, len(text) // 150)


def choose_story(stories, max_candidates=8):
    """Ask the LLM which candidate is real, interesting AI/EV news (not an ad,
    event promo or off-topic). Falls back to the top-ranked story."""
    cands = stories[:max_candidates]
    if len(cands) < 2:
        return cands[0]
    listing = "\n".join(f"{i}. [{s.get('lang')}] {s['title']} — {s.get('summary', '')[:160]}"
                         for i, s in enumerate(cands))
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content":
                      "Kanal 'Struja' pravi kratke video vesti o veštačkoj inteligenciji i "
                      "električnim automobilima za publiku u Srbiji. Izaberi JEDNU vest koja je "
                      "prava, zanimljiva vest na tu temu (ne reklama, ne najava događaja, ne "
                      "berzanski izveštaj, ne tema van AI/EV). Prednost imaju vesti bitne za "
                      "Srbiju/Balkan i konkretne vesti o automobilima.\n\n" + listing +
                      "\n\nOdgovori SAMO brojem."}],
        "temperature": 0.2,
        "max_tokens": 3000,
    }
    try:
        resp = http_post_json(f"{LLAMA}/v1/chat/completions", payload, timeout=240)
        content = resp["choices"][0]["message"].get("content") or ""
        m = re.findall(r"\b(\d+)\b", content)
        if m and 0 <= int(m[-1]) < len(cands):
            print(f"  [choose] LLM picked #{int(m[-1])}")
            return cands[int(m[-1])]
    except Exception as e:
        print(f"  [choose] failed ({e}); using top-ranked story")
    return cands[0]


def extract_headline(text):
    m = re.search(r'"headline"\s*:\s*"([^"]{3,120})"', text)
    return m.group(1).strip() if m else ""


def extract_queries(text):
    m = re.search(r'"image_queries"\s*:\s*\[(.*?)\]', text, re.S)
    if not m:
        return []
    qs = re.findall(r'"([^"]{2,60})"', m.group(1))
    return [q.strip() for q in qs if q.strip()][:5]


def next_speaker():
    """Peek the next character in the rotation (committed only on success)."""
    try:
        idx = (json.load(open(ROTATION_FILE)).get("last", -1) + 1) % len(ORDER)
    except Exception:
        idx = 0
    return ORDER[idx]


def commit_rotation(speaker):
    os.makedirs(OUT_DIR, exist_ok=True)
    json.dump({"last": ORDER.index(speaker)}, open(ROTATION_FILE, "w"))


def generate_via_llama(story, speaker, name):
    persona = PERSONAS[speaker]
    rod = "Ona" if persona["gender"] == "f" else "On"
    user_prompt = (
        f"Naslov: {story['title']}\n"
        f"Izvor: {story.get('outlet') or story['source']} (jezik: {story.get('lang', '?')})\n"
        f"Sadržaj: {story.get('summary', '')[:900] or '(samo naslov)'}\n\n"
        f"Osoba koja govori: {name} (id: {speaker}). {rod} govori u "
        f"{'ženskom' if persona['gender'] == 'f' else 'muškom'} rodu.\n"
        f"Glas i stil: {persona['voice']}; {persona['style']}\n\n"
        f"Napiši monolog za ovu osobu i ovu vest. \"speaker\" mora biti \"{speaker}\"."
    )
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.7,
        "max_tokens": 6000,  # the model reasons first; leave room for the JSON
    }
    resp = http_post_json(f"{LLAMA}/v1/chat/completions", payload)
    content = resp["choices"][0]["message"].get("content") or ""
    lines = extract_lines(content)
    if lines and len(lines) >= 4 and not has_diacritics(lines):
        print("  [retry] no Serbian diacritics, asking for a fix...")
        payload["messages"] += [{"role": "assistant", "content": content[-3000:]},
                                {"role": "user", "content":
                                 "Tekst nema dijakritike (č, ć, š, ž, đ). Napiši isti JSON ponovo, "
                                 "ispravnim srpskim pravopisom sa svim kvačicama."}]
        resp = http_post_json(f"{LLAMA}/v1/chat/completions", payload)
        fixed = resp["choices"][0]["message"].get("content") or ""
        fixed_lines = extract_lines(fixed)
        if fixed_lines and len(fixed_lines) >= 4:
            lines, content = fixed_lines, fixed
    if not lines or len(lines) < 4:
        print("  [retry] too few lines / truncated, retrying tighter...")
        payload["messages"] += [{"role": "assistant", "content": content[-2000:]},
                                {"role": "user", "content":
                                 "Ponovo: najviše 9 replika, ISKLJUČIVO JSON u traženom formatu."}]
        resp = http_post_json(f"{LLAMA}/v1/chat/completions", payload)
        content = resp["choices"][0]["message"].get("content") or ""
        lines = extract_lines(content)
    return lines, extract_queries(content), extract_headline(content)


def proofread(lines, name):
    """Second LLM pass: fix grammar/spelling/diacritics WITHOUT changing the
    meaning, order, or length. Returns the fixed lines, or the originals if the
    pass fails. The model still makes small errors ('celo svet', 'Da li bi vi')."""
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content":
                "Ti si lektor srpskog jezika za video scenario (kanal 'Struja'). "
                "Dobijs JSON sa replikama jednog govornika. Ispravi SAMO gramatiku, "
                "pravopis i dijakritike (č, ć, š, ž, đ). NE menjaj smisao, NE menjaj "
                "redosled replika, NE skraćuj ni ne produžuj, NE dodaješ ništa. "
                "Ekavica, latinica. Vrati ISTI JSON format: "
                "{\"lines\": [{\"speaker\": \"...\", \"text\": \"...\"}, ...]}"},
            {"role": "user", "content":  # noqa
                json.dumps({"lines": lines}, ensure_ascii=False)},
        ],
        "temperature": 0.2,
        "max_tokens": 5000,
    }
    try:
        resp = http_post_json(f"{LLAMA}/v1/chat/completions", payload, timeout=200)
        content = resp["choices"][0]["message"].get("content") or ""
        fixed = extract_lines(content)
        if fixed and len(fixed) >= 4:
            # sanity: don't let a bad proofread collapse the script
            if abs(len(fixed) - len(lines)) <= 2:
                print(f"  [proofread] {len(lines)} -> {len(fixed)} lines (grammar pass)")
                return fixed
    except Exception as e:
        print(f"  [proofread] failed ({e}); keeping original")
    return lines


def validate(lines, speaker):
    if not isinstance(lines, list) or not lines:
        return False, "not a non-empty list"
    clean = []
    for line in lines:
        text = re.sub(r"\s+", " ", str(line.get("text", ""))).strip().strip('"„“”')
        if text:
            clean.append({"speaker": speaker, "text": text})  # force episode character
    if len(clean) < 4:
        return False, f"only {len(clean)} usable lines"
    lines[:] = clean
    return True, "ok"


def pick_story(stories, index=None):
    if index is not None:
        return stories[min(index, len(stories) - 1)]
    used = load_used()
    fresh = [s for s in stories if story_key(s) not in used]
    return choose_story(fresh or stories)


FALLBACK_QUERIES = {
    "ev": ["electric car charging", "electric vehicle", "EV battery"],
    "ai": ["artificial intelligence", "humanoid robot", "data center servers"],
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--story-index", type=int, default=None)
    ap.add_argument("--speaker", choices=ORDER, help="force character")
    ap.add_argument("--input", help="use a provided script JSON instead of generating")
    ap.add_argument("--out", help="output JSON path")
    ap.add_argument("--no-proofread", action="store_true", help="skip the grammar proofread pass")
    args = ap.parse_args()

    os.makedirs(OUT_DIR, exist_ok=True)
    names = team_names()
    story = None

    if args.input:
        data = json.load(open(args.input, encoding="utf-8"))
        lines = data["lines"] if isinstance(data, dict) and "lines" in data else data
        speaker = (data.get("speaker") if isinstance(data, dict) else None) or args.speaker or "host"
        story_title = data.get("story_title", "manual") if isinstance(data, dict) else "manual"
        queries = data.get("image_queries", []) if isinstance(data, dict) else []
        headline = data.get("headline", "") if isinstance(data, dict) else ""
    else:
        if not os.path.exists(STORIES):
            print("No stories found. Run fetch_news.py first.", file=sys.stderr)
            sys.exit(1)
        stories = json.load(open(STORIES, encoding="utf-8"))["stories"]
        if not stories:
            print("Stories file is empty.", file=sys.stderr)
            sys.exit(1)
        story = pick_story(stories, args.story_index)
        speaker = args.speaker or next_speaker()
        print(f"Story: {story['title']}")
        print(f"Speaker: {names[speaker]} ({speaker})")
        print(f"Generating monologue via llama ({MODEL})...")
        lines, queries, headline = generate_via_llama(story, speaker, names[speaker])
        story_title = story["title"]
        if lines is None:
            print("Model did not return valid JSON.", file=sys.stderr)
            sys.exit(2)
        if not args.no_proofread:
            lines = proofread(lines, names[speaker])

    ok, msg = validate(lines, speaker)
    if not ok:
        print(f"Validation failed: {msg}", file=sys.stderr)
        sys.exit(3)
    if not queries:
        queries = FALLBACK_QUERIES.get((story or {}).get("topic", "ev"), FALLBACK_QUERIES["ev"])

    out_path = args.out or os.path.join(OUT_DIR, "latest_dialogue.json")
    payload = {
        "story_title": story_title,
        "headline": headline or story_title[:60],
        "story": {k: story.get(k) for k in ("title", "link", "source", "outlet", "lang",
                                             "topic", "published")} if story else None,
        "speaker": speaker,
        "speaker_name": names[speaker],
        "image_queries": queries,
        "lines": lines,
        "line_count": len(lines),
        "format": "monologue",
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    # commit state only after a successful script
    if not args.input and not args.speaker:
        commit_rotation(speaker)
    if story is not None:
        mark_used(story)

    print(f"Wrote {len(lines)} lines ({names[speaker]}) -> {out_path}")
    print(f"Image queries: {queries}")
    for line in lines:
        print(f"  {line['text']}")


if __name__ == "__main__":
    main()
