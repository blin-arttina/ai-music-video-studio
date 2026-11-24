"""
Built-in AI Music Maker -- works on Render's free plan, no GPU needed.

How it works:
  1. A composer writes the song as notes (an "arrangement"): tempo, key,
     a chord for every bar, a melody, a drum style and which instruments
     to use. If ANTHROPIC_API_KEY is set, Claude writes the arrangement
     from the user's description. If not, a built-in rule-based composer
     writes one instead, so the feature always works.
  2. This module plays those notes with simple synthesized instruments
     (piano, bell, strings, pad, organ, synth, flute, bass, drums) and
     writes a stereo 16-bit WAV file.

Instrumental only -- no singing. The sound is basic (think keyboard
demo, not a studio recording). The arrangement format is kept simple
and separate from the renderer on purpose, so a better engine (onbgm,
ACE-Step) can replace the renderer later without changing the rest of
the app.
"""

import hashlib
import json
import os
import random
import re
import wave

import numpy as np

SAMPLE_RATE = 32000

NOTE_INDEX = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
MELODY_INSTRUMENTS = ("piano", "bell", "strings", "synth", "flute", "organ")
CHORD_INSTRUMENTS = ("pad", "piano", "strings", "organ")
DRUM_STYLES = ("none", "soft", "basic", "four_on_floor", "halftime", "shuffle")
LENGTHS = {"short": 8, "medium": 16, "long": 32}

CHORD_QUALITIES = {
    "": (0, 4, 7), "maj": (0, 4, 7), "m": (0, 3, 7), "min": (0, 3, 7),
    "7": (0, 4, 7, 10), "maj7": (0, 4, 7, 11), "m7": (0, 3, 7, 10),
    "dim": (0, 3, 6), "aug": (0, 4, 8), "sus2": (0, 2, 7), "sus4": (0, 5, 7),
    "6": (0, 4, 7, 9), "m6": (0, 3, 7, 9), "9": (0, 4, 7, 10, 14), "add9": (0, 4, 7, 14),
}


class MusicMakerError(Exception):
    pass


# --------------------------------------------------------------------
# Note / chord helpers
# --------------------------------------------------------------------

def note_to_midi(note: str) -> int:
    """'C4' -> 60, 'F#5' -> 78, 'Bb3' -> 58."""
    m = re.fullmatch(r"\s*([A-Ga-g])([#b]?)(-?\d)\s*", str(note))
    if not m:
        raise ValueError(f"bad note {note!r}")
    letter, accidental, octave = m.groups()
    value = NOTE_INDEX[letter.upper()] + (1 if accidental == "#" else -1 if accidental == "b" else 0)
    return 12 * (int(octave) + 1) + value


def parse_chord(name: str):
    """'Am7' -> (root pitch class 9, intervals). Unknown qualities fall back to a plain triad."""
    m = re.fullmatch(r"\s*([A-Ga-g])([#b]?)(.*?)\s*", str(name))
    if not m:
        raise ValueError(f"bad chord {name!r}")
    letter, accidental, quality = m.groups()
    root = (NOTE_INDEX[letter.upper()] + (1 if accidental == "#" else -1 if accidental == "b" else 0)) % 12
    quality = quality.split("/")[0]  # ignore slash bass notes
    intervals = CHORD_QUALITIES.get(quality)
    if intervals is None:
        intervals = CHORD_QUALITIES["m"] if quality.startswith(("m", "min")) and not quality.startswith("maj") else CHORD_QUALITIES[""]
    return root, intervals


def midi_to_freq(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


# --------------------------------------------------------------------
# Arrangement: validate whatever the composer produced
# --------------------------------------------------------------------

def clean_arrangement(raw: dict, bars_wanted: int) -> dict:
    """Clamps and repairs an arrangement so the renderer can always play it."""
    if not isinstance(raw, dict):
        raise MusicMakerError("The composer didn't return a usable song.")
    tempo = int(min(180, max(60, int(float(raw.get("tempo", 100) or 100)))))

    chords = [str(c) for c in (raw.get("chords") or []) if str(c).strip()]
    good_chords = []
    for c in chords:
        try:
            parse_chord(c)
            good_chords.append(c.strip())
        except ValueError:
            continue
    if not good_chords:
        good_chords = ["C", "G", "Am", "F"]
    bars = max(4, min(32, int(bars_wanted)))
    good_chords = (good_chords * (bars // len(good_chords) + 1))[:bars]

    total_beats = bars * 4
    melody = []
    for n in raw.get("melody") or []:
        try:
            beat = float(n.get("beat"))
            length = float(n.get("length", 1))
            midi = note_to_midi(n.get("note"))
        except (TypeError, ValueError, AttributeError):
            continue
        if beat < 0 or beat >= total_beats:
            continue
        while midi < 55:
            midi += 12
        while midi > 88:
            midi -= 12
        length = max(0.25, min(8.0, length, total_beats - beat))
        melody.append({"beat": round(beat, 3), "midi": midi, "length": round(length, 3)})
    melody.sort(key=lambda x: x["beat"])

    inst = raw.get("instruments") or {}
    melody_inst = inst.get("melody") if inst.get("melody") in MELODY_INSTRUMENTS else "piano"
    chord_inst = inst.get("chords") if inst.get("chords") in CHORD_INSTRUMENTS else "pad"
    drums = raw.get("drums") if raw.get("drums") in DRUM_STYLES else "basic"
    bass = bool(raw.get("bass", True))

    return {
        "title": str(raw.get("title") or "Untitled Song")[:80],
        "tempo": tempo,
        "key": str(raw.get("key") or "")[:20],
        "bars": bars,
        "chords": good_chords,
        "melody": melody,
        "instruments": {"melody": melody_inst, "chords": chord_inst},
        "drums": drums,
        "bass": bass,
    }


# --------------------------------------------------------------------
# Composers
# --------------------------------------------------------------------

COMPOSER_SYSTEM_PROMPT = """You are a composer for a simple instrumental music engine.
Write an ORIGINAL instrumental piece (do not copy any existing song's melody) and reply with ONLY a JSON object, no other text:
{
  "title": "short original title",
  "tempo": 60-180 (beats per minute),
  "key": "e.g. A minor",
  "chords": ["one chord name per bar, exactly BARS entries, e.g. Am, F, C, G, Dm7, Gsus4, Cmaj7"],
  "melody": [{"beat": start beat counted from 0 (4 beats per bar, may be fractional like 2.5), "note": "scientific pitch like E5, F#4, Bb4 (keep between C4 and C6)", "length": beats}],
  "instruments": {"melody": one of piano|bell|strings|synth|flute|organ, "chords": one of pad|piano|strings|organ},
  "drums": one of none|soft|basic|four_on_floor|halftime|shuffle,
  "bass": true or false
}
Rules: the song is exactly BARS bars of 4/4. The melody should fit the chords, have phrases with rests between them, repeat and vary a main motif, and end on the key's root note in the last bar. Use roughly 2 to 6 melody notes per bar. Match the tempo, instruments and drums to the genre and mood."""


def compose_with_claude(description: str, genre: str, mood: str, tempo, bars: int) -> dict:
    import anthropic
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    request_text = (
        f"BARS = {bars}\n"
        f"Description: {description or 'a pleasant original instrumental'}\n"
        f"Genre: {genre or 'any'}\nMood: {mood or 'any'}\n"
        f"Tempo: {tempo or 'your choice'}"
    )
    message = client.messages.create(
        model=os.environ.get("AI_MUSIC_COMPOSER_MODEL", "claude-sonnet-5"),
        max_tokens=6000,
        system=COMPOSER_SYSTEM_PROMPT.replace("BARS", str(bars)),
        messages=[{"role": "user", "content": request_text}],
    )
    text = "".join(block.text for block in message.content if hasattr(block, "text"))
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise MusicMakerError("The AI composer didn't return a song.")
    return json.loads(match.group(0))


MOOD_PROGRESSIONS = {
    "sad": [["Am", "F", "C", "G"], ["Am", "Dm", "E", "Am"], ["Em", "C", "G", "D"]],
    "happy": [["C", "G", "Am", "F"], ["G", "D", "Em", "C"], ["F", "C", "G", "C"]],
    "calm": [["Cmaj7", "Am7", "Fmaj7", "G"], ["Dm7", "G", "Cmaj7", "Am7"]],
    "dark": [["Dm", "Bb", "Gm", "A"], ["Em", "C", "Am", "B7"]],
    "epic": [["Am", "F", "C", "G"], ["Dm", "Bb", "F", "C"]],
}


def compose_built_in(description: str, genre: str, mood: str, tempo, bars: int) -> dict:
    """Rule-based composer used when no AI key is set. Same description -> same song."""
    seed = int(hashlib.sha256(f"{description}|{genre}|{mood}|{tempo}".encode()).hexdigest()[:8], 16)
    rng = random.Random(seed)
    words = f"{description} {genre} {mood}".lower()
    mood_key = next((k for k in MOOD_PROGRESSIONS if k in words), None)
    if mood_key is None:
        mood_key = "sad" if any(w in words for w in ("blue", "lonely", "miss", "cry", "loss")) else \
                   "calm" if any(w in words for w in ("relax", "sleep", "peace", "lofi", "lo-fi", "soft", "ambient")) else \
                   "epic" if any(w in words for w in ("battle", "hero", "big", "cinematic", "rock")) else "happy"
    progression = rng.choice(MOOD_PROGRESSIONS[mood_key])
    default_tempo = {"sad": 76, "calm": 70, "dark": 90, "epic": 120, "happy": 112}[mood_key]
    try:
        tempo_val = int(tempo) if tempo else default_tempo
    except (TypeError, ValueError):
        tempo_val = default_tempo

    # Build a 2-bar motif from chord tones, then repeat it with small changes.
    def chord_tones(chord):
        root, intervals = parse_chord(chord)
        return [60 + root + i for i in intervals[:3]] + [72 + root]

    rhythm = rng.choice([[0, 1, 2, 3], [0, 1.5, 2, 3], [0, 0.5, 1, 2, 3], [0, 2, 2.5, 3]])
    melody = []
    for bar in range(bars):
        tones = chord_tones(progression[bar % len(progression)])
        if bar == bars - 1:
            root, _ = parse_chord(progression[0])
            melody.append({"beat": bar * 4, "note": midi_name(72 + root if 72 + root <= 79 else 60 + root), "length": 4})
            break
        if bar % 4 == 3:  # breathe at the end of each phrase
            melody.append({"beat": bar * 4, "note": midi_name(rng.choice(tones)), "length": 2})
            continue
        for i, beat in enumerate(rhythm):
            nxt = rhythm[i + 1] if i + 1 < len(rhythm) else 4
            tone = tones[(i + bar) % len(tones)] if rng.random() < 0.7 else rng.choice(tones)
            melody.append({"beat": bar * 4 + beat, "note": midi_name(tone), "length": nxt - beat})

    instruments = {
        "sad": {"melody": "piano", "chords": "strings"},
        "calm": {"melody": "bell", "chords": "pad"},
        "dark": {"melody": "synth", "chords": "organ"},
        "epic": {"melody": "strings", "chords": "pad"},
        "happy": {"melody": "piano", "chords": "piano"},
    }[mood_key]
    drums = {"sad": "soft", "calm": "soft", "dark": "halftime", "epic": "basic", "happy": "basic"}[mood_key]
    if any(w in words for w in ("dance", "edm", "disco", "club", "house")):
        drums = "four_on_floor"
    if any(w in words for w in ("blues", "swing", "jazz", "shuffle")):
        drums = "shuffle"
    return {
        "title": (description or "Built-in Song").strip().title()[:60],
        "tempo": tempo_val,
        "chords": progression,
        "melody": melody,
        "instruments": instruments,
        "drums": drums,
        "bass": True,
    }


def midi_name(midi: int) -> str:
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    return f"{names[midi % 12]}{midi // 12 - 1}"


# --------------------------------------------------------------------
# Instruments (simple synthesis)
# --------------------------------------------------------------------

def _envelope(n: int, attack: float, decay: float, sustain: float, release: float) -> np.ndarray:
    a = max(1, int(attack * SAMPLE_RATE))
    r = max(1, int(release * SAMPLE_RATE))
    env = np.full(n, sustain, dtype=np.float64)
    a = min(a, n)
    env[:a] = np.linspace(0, 1, a, endpoint=False)
    d = max(1, int(decay * SAMPLE_RATE))
    d_end = min(n, a + d)
    if d_end > a:
        env[a:d_end] = np.linspace(1, sustain, d_end - a, endpoint=False)
    r = min(r, n)
    env[n - r:] *= np.linspace(1, 0, r)
    return env


def instrument_tone(name: str, freq: float, seconds: float) -> np.ndarray:
    n = max(1, int(seconds * SAMPLE_RATE))
    t = np.arange(n) / SAMPLE_RATE
    w = 2 * np.pi * freq * t
    if name == "piano":
        sig = np.sin(w) + 0.5 * np.sin(2 * w) + 0.25 * np.sin(3 * w) + 0.1 * np.sin(4 * w)
        sig *= np.exp(-t * (2.2 + freq / 600))
        sig *= _envelope(n, 0.005, 0.05, 1.0, 0.06)
    elif name == "bell":
        sig = np.sin(w) + 0.6 * np.sin(2.76 * w) + 0.3 * np.sin(5.4 * w)
        sig *= np.exp(-t * 2.5)
        sig *= _envelope(n, 0.003, 0.02, 1.0, 0.08)
    elif name == "strings":
        vib = 0.004 * np.sin(2 * np.pi * 5.5 * t)
        ph = w * (1 + vib)
        sig = sum(np.sin(k * ph) / k for k in range(1, 7))
        sig *= _envelope(n, 0.12, 0.1, 0.85, 0.2)
    elif name == "pad":
        sig = np.sin(w) + np.sin(w * 1.004) + 0.5 * np.sin(2 * w * 0.998)
        sig *= _envelope(n, 0.35, 0.2, 0.8, 0.4)
    elif name == "organ":
        sig = np.sin(w) + 0.7 * np.sin(2 * w) + 0.5 * np.sin(3 * w) + 0.3 * np.sin(4 * w)
        sig *= _envelope(n, 0.02, 0.05, 0.9, 0.08)
    elif name == "synth":
        saw = 2 * ((freq * t) % 1.0) - 1
        sig = 0.6 * saw + 0.4 * np.sin(w)
        sig *= _envelope(n, 0.01, 0.15, 0.6, 0.1)
    elif name == "flute":
        vib = 0.006 * np.sin(2 * np.pi * 5 * t)
        sig = np.sin(w * (1 + vib)) + 0.15 * np.sin(2 * w)
        sig += 0.03 * np.random.default_rng(int(freq)).standard_normal(n)
        sig *= _envelope(n, 0.06, 0.05, 0.85, 0.1)
    elif name == "bass":
        sig = np.sin(w) + 0.35 * np.sin(2 * w)
        sig *= _envelope(n, 0.01, 0.2, 0.7, 0.08)
    else:
        sig = np.sin(w) * _envelope(n, 0.01, 0.1, 0.7, 0.1)
    return sig


def _drum(kind: str, rng) -> np.ndarray:
    if kind == "kick":
        n = int(0.35 * SAMPLE_RATE)
        t = np.arange(n) / SAMPLE_RATE
        freq = 45 + 90 * np.exp(-t * 30)
        phase = 2 * np.pi * np.cumsum(freq) / SAMPLE_RATE
        return np.sin(phase) * np.exp(-t * 9) * 1.2
    if kind == "snare":
        n = int(0.22 * SAMPLE_RATE)
        t = np.arange(n) / SAMPLE_RATE
        noise = rng.standard_normal(n)
        return (0.7 * noise * np.exp(-t * 18) + 0.4 * np.sin(2 * np.pi * 190 * t) * np.exp(-t * 25)) * 0.6
    n = int(0.06 * SAMPLE_RATE)  # hat
    t = np.arange(n) / SAMPLE_RATE
    noise = rng.standard_normal(n)
    noise = np.diff(noise, prepend=0)  # brighter
    return noise * np.exp(-t * 70) * 0.18


DRUM_PATTERNS = {
    # beat positions within one 4/4 bar
    "soft": {"kick": [0, 2.5], "snare": [], "hat": [0, 1, 2, 3]},
    "basic": {"kick": [0, 2, 2.5], "snare": [1, 3], "hat": [0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5]},
    "four_on_floor": {"kick": [0, 1, 2, 3], "snare": [1, 3], "hat": [0.5, 1.5, 2.5, 3.5]},
    "halftime": {"kick": [0, 1.5], "snare": [2], "hat": [0, 1, 2, 3]},
    "shuffle": {"kick": [0, 2], "snare": [1, 3], "hat": [0, 0.667, 1, 1.667, 2, 2.667, 3, 3.667]},
}


# --------------------------------------------------------------------
# Renderer
# --------------------------------------------------------------------

def render_arrangement(arr: dict, out_path: str) -> float:
    """Plays a cleaned arrangement and writes a stereo 16-bit WAV. Returns length in seconds."""
    spb = 60.0 / arr["tempo"]  # seconds per beat
    total_beats = arr["bars"] * 4
    total_seconds = total_beats * spb + 2.0  # room for the last note to ring out
    n_total = int(total_seconds * SAMPLE_RATE)
    left = np.zeros(n_total)
    right = np.zeros(n_total)

    def add(sig, start_sec, gain, pan):
        s = int(start_sec * SAMPLE_RATE)
        if s >= n_total:
            return
        e = min(n_total, s + len(sig))
        chunk = sig[: e - s] * gain
        left[s:e] += chunk * (1 - pan)
        right[s:e] += chunk * (1 + pan)

    # Chords: one sustained voicing per bar
    chord_inst = arr["instruments"]["chords"]
    for bar, chord in enumerate(arr["chords"]):
        root, intervals = parse_chord(chord)
        start = bar * 4 * spb
        if chord_inst == "piano":
            hits = [(0, 2), (2, 2)]  # two hits per bar
        else:
            hits = [(0, 4)]
        for offset, length in hits:
            for iv in intervals[:4]:
                midi = 48 + root + iv
                if midi < 52:
                    midi += 12
                tone = instrument_tone(chord_inst, midi_to_freq(midi), length * spb + 0.3)
                add(tone, start + offset * spb, 0.07, -0.25)

    # Bass: root note on beats 1 and 3
    if arr["bass"]:
        for bar, chord in enumerate(arr["chords"]):
            root, intervals = parse_chord(chord)
            for offset, iv in ((0, 0), (2, intervals[2] if len(intervals) > 2 and arr["drums"] in ("basic", "four_on_floor", "shuffle") else 0)):
                midi = 36 + root + iv
                tone = instrument_tone("bass", midi_to_freq(midi), 1.9 * spb)
                add(tone, (bar * 4 + offset) * spb, 0.22, 0.0)

    # Melody
    melody_inst = arr["instruments"]["melody"]
    for note in arr["melody"]:
        tone = instrument_tone(melody_inst, midi_to_freq(note["midi"]), note["length"] * spb + 0.15)
        add(tone, note["beat"] * spb, 0.16, 0.2)

    # Drums (soft intro: no drums in the first bar of songs with 8+ bars)
    pattern = DRUM_PATTERNS.get(arr["drums"])
    if pattern:
        rng = np.random.default_rng(7)
        sounds = {k: _drum(k, rng) for k in ("kick", "snare", "hat")}
        gains = {"kick": 0.5, "snare": 0.35, "hat": 0.5}
        pans = {"kick": 0.0, "snare": 0.05, "hat": -0.3}
        first_bar = 1 if arr["bars"] >= 8 else 0
        for bar in range(first_bar, arr["bars"]):
            for kind, beats in pattern.items():
                for b in beats:
                    add(sounds[kind], (bar * 4 + b) * spb, gains[kind], pans[kind])

    # Master: gentle fade out, normalize, soft clip
    fade = int(min(3.0, total_seconds / 4) * SAMPLE_RATE)
    ramp = np.linspace(1, 0, fade)
    left[-fade:] *= ramp
    right[-fade:] *= ramp
    peak = max(np.abs(left).max(), np.abs(right).max(), 1e-9)
    left = np.tanh(left / peak * 1.1) * 0.89
    right = np.tanh(right / peak * 1.1) * 0.89

    stereo = np.empty(n_total * 2, dtype=np.int16)
    stereo[0::2] = (left * 32767).astype(np.int16)
    stereo[1::2] = (right * 32767).astype(np.int16)
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(stereo.tobytes())
    return total_seconds


# --------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------

def make_song(description: str, genre: str, mood: str, tempo, length: str, out_dir: str) -> dict:
    bars = LENGTHS.get(length, 16)
    composer = "built-in composer"
    raw = None
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            raw = compose_with_claude(description, genre, mood, tempo, bars)
            composer = "Claude"
        except Exception:  # noqa: BLE001 -- fall back rather than fail
            raw = None
    if raw is None:
        raw = compose_built_in(description, genre, mood, tempo, bars)
    arr = clean_arrangement(raw, bars)
    if len(arr["melody"]) < 4:  # Claude's melody was unusable -> use the built-in one
        arr = clean_arrangement(compose_built_in(description, genre, mood, tempo, bars), bars)
        composer = "built-in composer"
    if tempo:
        try:
            arr["tempo"] = int(min(180, max(60, int(tempo))))
        except (TypeError, ValueError):
            pass

    os.makedirs(out_dir, exist_ok=True)
    safe_title = re.sub(r"[^A-Za-z0-9]+", "-", arr["title"]).strip("-")[:40] or "song"
    out_path = os.path.join(out_dir, f"{safe_title}-{os.urandom(3).hex()}.wav")
    seconds = render_arrangement(arr, out_path)
    return {
        "audio_path": out_path,
        "title": arr["title"],
        "tempo": arr["tempo"],
        "key": arr["key"],
        "chords": arr["chords"],
        "instruments": arr["instruments"],
        "drums": arr["drums"],
        "seconds": round(seconds, 1),
        "composer": composer,
    }
