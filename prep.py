#!/usr/bin/env python3
"""
D JSON — song prep script
=========================

Gets every song ready for live mixing, so the two-deck mixer never has to do
heavy audio work while you're performing.

For each song in  songs/  it:
  1. finds the tempo (BPM) and where the beats and bars fall
  2. time-stretches the song to one shared tempo (128 BPM by default),
     so any two songs are already beatmatched
  3. evens out the volume between songs
  4. saves the result to  prepped/  and records everything in  library.json

Songs that were already prepped (and haven't changed) are skipped, so re-running
after adding a few new songs is fast.

Usage
-----
  python prep.py                          # prep everything in songs/
  python prep.py jamendo --tags house     # download free Creative Commons house tracks first
  python prep.py list                     # show the library
  python prep.py --target-bpm 126         # use a different shared tempo
  python prep.py --force                  # redo every song
  python prep.py check "stereo love"      # hear clicks on the detected beats, to check them

Fixing a song by hand (overrides.json, next to this script)
-----------------------------------------------------------
If `check` shows the clicks are off, add the song's file name with any of these fixes:
  {
    "02 - Stereo Love (Original).mp3": {"shift_beats": 0.5},   clicks are between the kicks
    "01 - Baby [feat. Ludacris].mp3":   {"bpm": 130},          the tempo is wrong
    "01 - Gangnam Style.mp3":           {"shift_bar": 1},      the high click isn't on beat 1
    "06 - Janam Janam ...mp3":          {"allow": true}        keep it even though it's a big stretch
  }

Setup (Mac)
-----------
  pip install librosa soundfile numpy requests mutagen pyrubberband
  brew install ffmpeg rubberband          # ffmpeg reads .m4a; rubberband gives the best-sounding stretch
"""

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
SONGS_DIR = ROOT / "songs"
OUT_DIR = ROOT / "prepped"
LIBRARY_PATH = ROOT / "library.json"
CREDITS_PATH = SONGS_DIR / "jamendo_credits.json"
OVERRIDES_PATH = ROOT / "overrides.json"
CHECKS_DIR = ROOT / "checks"

AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".aif", ".aiff"}
SR = 44100              # sample rate of the prepped files
ANALYSIS_SR = 22050     # lower rate is plenty for finding beats, and twice as fast
HOP = 512
TARGET_RMS_DB = -14.0   # loudness every song is evened out to
ONSET_LAG = 0.02        # seconds; measured on test tracks with known beat positions


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def slugify(text):
    text = re.sub(r"[^\w\s-]", "", text.lower())
    return re.sub(r"[\s_-]+", "-", text).strip("-")[:60] or "song"


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False))


def read_tags(path):
    """Title and artist from the file's tags, falling back to 'Artist - Title' in the filename."""
    title = artist = None
    try:
        import mutagen
        tags = mutagen.File(path, easy=True)
        if tags:
            title = (tags.get("title") or [None])[0]
            artist = (tags.get("artist") or [None])[0]
    except Exception:
        pass
    if not title:
        stem = re.sub(r"\s*\[jamendo \d+\]$", "", path.stem)
        if " - " in stem:
            artist_guess, title = stem.split(" - ", 1)
            artist = artist or artist_guess
        else:
            title = stem
    return title.strip(), (artist or "Unknown artist").strip()


def load_audio(path):
    """Returns stereo float audio, shape (2, samples), at SR. Uses ffmpeg for formats
    soundfile can't open (like iTunes .m4a)."""
    import soundfile as sf
    try:
        data, rate = sf.read(str(path), dtype="float32", always_2d=True)
        audio = data.T
    except Exception:
        import subprocess
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le",
                              "-ac", "2", "-ar", str(SR), "-"], capture_output=True, check=True).stdout
        audio, rate = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).T, SR
    if audio.shape[0] == 1:
        audio = np.vstack([audio, audio])
    audio = audio[:2]
    if rate != SR:
        import librosa
        audio = librosa.resample(audio, orig_sr=rate, target_sr=SR)
    return np.ascontiguousarray(audio, dtype=np.float32)


# --------------------------------------------------------------------------
# Beat analysis
# --------------------------------------------------------------------------

def fold_to_target(bpm, target):
    """Beat trackers sometimes report half or double the real tempo.
    Pick the octave (x0.5, x1, x2 ...) closest to the target tempo."""
    k = round(math.log2(target / bpm))
    return bpm * (2 ** k)


def tempo_strength(env, frame_rate, candidates):
    """How strongly the hits repeat at each candidate tempo."""
    t = np.arange(len(env)) / frame_rate
    w = np.clip(env - env.mean(), 0, None)
    return np.array([abs(np.sum(w * np.exp(2j * np.pi * t * bpm / 60.0))) for bpm in candidates])


def rough_tempo(full_env, frame_rate, target):
    """Find the beat by asking: after how long does the WHOLE rhythm (kicks, snares, hi-hats)
    repeat itself? That's autocorrelation. A real beat repeats after 1, 2 and 4 beats (a bar),
    so all three are added up. This ignores the fake tempos that a syncopated bassline
    creates (e.g. 5 bass notes per bar looks like 1.25x the real tempo)."""
    e = full_env - full_env.mean()
    n = len(e)
    spec = np.fft.rfft(e, 2 * n)
    acf = np.fft.irfft(spec * np.conj(spec))[:n]
    acf /= acf[0] + 1e-9
    lags = np.arange(n)

    def at(lag):
        return np.interp(lag, lags, acf)

    bpms = np.arange(60.0, 200.0, 0.1)
    periods = 60.0 * frame_rate / bpms
    scores = at(periods) + at(2 * periods) + at(4 * periods)
    # half and double tempo score almost the same, so among the near-best pick the one
    # that lands nearest the target tempo
    good = bpms[scores >= scores.max() - 0.03]
    best = min(good, key=lambda b: abs(fold_to_target(b, target) - target))
    return fold_to_target(best, target)


def grid_score(env, period_frames, phase_step=0.25):
    """Average kick strength on the best-aligned grid of beats at this spacing.
    Even a 0.05 BPM error makes the grid slide off the kicks over a whole song, so this
    pins the tempo down precisely."""
    n = len(env)
    k = np.arange(int((n - 1) / period_frames))
    offsets = np.arange(0, period_frames, phase_step)
    idx = np.round(offsets[:, None] + k[None, :] * period_frames).astype(int)
    return float(env[np.clip(idx, 0, n - 1)].mean(axis=1).max())


def fit_beat_grid(full_env, kick_env, frame_rate, target):
    """Dance music has a steady tempo, so fit one exact grid of beats to the whole song.
    1. Tempo: rough estimate from the whole rhythm, then fine-tuned to 0.01 BPM on the kicks.
    2. Where the beats fall: slide that grid along the kick-drum hits until it lines up best
       (hi-hats sit between beats, so they're left out: they'd pull the grid half a beat off).
    Returns (bpm, time of the first beat in seconds)."""
    rough = rough_tempo(full_env, frame_rate, target)
    env = np.clip(kick_env - np.median(kick_env), 0, None)
    near = np.arange(rough * 0.985, rough * 1.015, 0.05)
    bpm = near[np.argmax([grid_score(env, 60.0 / b * frame_rate, 0.5) for b in near])]
    fine = np.arange(bpm - 0.1, bpm + 0.1, 0.005)
    bpm = float(fine[np.argmax([grid_score(env, 60.0 / b * frame_rate) for b in fine])])

    period_frames = 60.0 / bpm * frame_rate
    n = len(kick_env)
    k = np.arange(int(n / period_frames))
    best_score, best_offset = -1.0, 0.0
    for offset in np.arange(0, period_frames, 0.25):
        idx = np.round(offset + k * period_frames).astype(int)
        idx = idx[idx < n]
        score = kick_env[idx].mean()
        if score > best_score:
            best_score, best_offset = score, offset
    return bpm, best_offset / frame_rate


def find_downbeat(low_env, first_beat, period, frame_rate, n_frames):
    """Guess which of every 4 beats starts a bar: the one where the bass hits hardest."""
    # allow ±1 frame of wobble around each beat
    wide = np.maximum(low_env, np.maximum(np.roll(low_env, 1), np.roll(low_env, -1)))
    scores = []
    for p in range(4):
        times = first_beat + (np.arange(4 * 400) * 4 + p) * period
        idx = np.round(times * frame_rate).astype(int)
        idx = idx[idx < n_frames]
        scores.append(wide[idx].mean() if len(idx) else 0.0)
    return first_beat + int(np.argmax(scores)) * period


def analyze(audio_mono, target_bpm):
    import librosa
    y = librosa.resample(audio_mono, orig_sr=SR, target_sr=ANALYSIS_SR)
    frame_rate = ANALYSIS_SR / HOP

    # bass-only onsets (kick drums): used to find the tempo, place the beats and find bar starts
    mel = librosa.feature.melspectrogram(y=y, sr=ANALYSIS_SR, hop_length=HOP, n_mels=64, fmax=8000)
    mel_freqs = librosa.mel_frequencies(n_mels=64, fmax=8000)
    low = librosa.onset.onset_strength(S=librosa.power_to_db(mel[mel_freqs < 150]), sr=ANALYSIS_SR,
                                       hop_length=HOP)
    full = librosa.onset.onset_strength(y=y, sr=ANALYSIS_SR, hop_length=HOP)
    bpm, first_beat = fit_beat_grid(full, low, frame_rate, target_bpm)
    downbeat = find_downbeat(low, first_beat, 60.0 / bpm, frame_rate, len(low))
    # onset detection reacts about 20 ms after the hit itself; correct for that
    period = 60.0 / bpm
    return bpm, (first_beat - ONSET_LAG) % period, (downbeat - ONSET_LAG) % (4 * period)


# --------------------------------------------------------------------------
# Audio processing
# --------------------------------------------------------------------------

_warned_rubberband = False

def time_stretch(stereo, rate):
    """Speed up (rate > 1) or slow down (rate < 1) without changing the pitch."""
    global _warned_rubberband
    if abs(rate - 1.0) < 1e-4:
        return stereo
    try:
        import pyrubberband as pyrb
        return pyrb.time_stretch(stereo.T, SR, rate).T
    except Exception:
        if not _warned_rubberband:
            print("  (rubberband not found, using librosa's stretch: fine, but slightly less clean."
                  " `brew install rubberband` + `pip install pyrubberband` for the best sound)")
            _warned_rubberband = True
        import librosa
        return np.stack([librosa.effects.time_stretch(ch, rate=rate) for ch in stereo])


def even_out_volume(stereo):
    rms = np.sqrt(np.mean(stereo ** 2)) + 1e-9
    gain = 10 ** (TARGET_RMS_DB / 20) / rms
    out = stereo * gain
    peak = np.max(np.abs(out))
    if peak > 0.98:              # never clip
        out *= 0.98 / peak
    return out


# --------------------------------------------------------------------------
# Prep
# --------------------------------------------------------------------------

def prep_song(path, target_bpm, max_stretch, credits):
    import soundfile as sf

    title, artist = read_tags(path)
    audio = load_audio(path)
    duration = audio.shape[1] / SR

    bpm, first_beat, downbeat = analyze(audio.mean(axis=0), target_bpm)

    # manual fixes from overrides.json, for the rare song the analysis gets wrong
    fix = load_json(OVERRIDES_PATH, {}).get(path.name, {})
    if fix.get("bpm"):
        bpm = float(fix["bpm"])
    period = 60.0 / bpm
    if fix.get("shift_beats"):
        first_beat = (first_beat + float(fix["shift_beats"]) * period) % period
        downbeat = (downbeat + float(fix["shift_beats"]) * period) % (4 * period)
    if fix.get("shift_bar"):
        downbeat = (downbeat + int(fix["shift_bar"]) * period) % (4 * period)
    if fix.get("allow"):
        max_stretch = 1.0

    rate = target_bpm / bpm
    entry = {
        "title": title,
        "artist": artist,
        "source": "jamendo" if path.name in credits else "purchased",
        "src_file": path.name,
        "src_mtime": path.stat().st_mtime,
        "original_bpm": round(bpm, 2),
        "stretch": round(rate, 4),
    }
    if fix:
        entry["fix"] = fix
    if path.name in credits:
        entry["license"] = credits[path.name].get("license")
        entry["credit_url"] = credits[path.name].get("url")

    if abs(rate - 1) > max_stretch:
        entry["status"] = "too far from target tempo"
        return entry

    stretched = even_out_volume(time_stretch(audio, rate))
    slug = slugify(f"{artist} {title}")
    OUT_DIR.mkdir(exist_ok=True)
    out_path = OUT_DIR / f"{slug}.wav"
    sf.write(out_path, stretched.T, SR, subtype="PCM_16")

    period = 60.0 / target_bpm
    entry.update({
        "id": slug,
        "file": str(out_path.relative_to(ROOT)),
        "bpm": target_bpm,
        "beat_period": period,
        "first_beat": round(first_beat / rate, 4),      # seconds, in the stretched file
        "first_downbeat": round(downbeat / rate, 4),    # start of the first bar (best guess)
        "duration": round(duration / rate, 2),
        "status": "ready",
    })
    return entry


def run_prep(args):
    if not SONGS_DIR.exists():
        SONGS_DIR.mkdir()
        print(f"Made {SONGS_DIR.name}/ — put your songs in there, then run this again.")
        return

    files = sorted(p for p in SONGS_DIR.iterdir() if p.suffix.lower() in AUDIO_EXTS)
    if not files:
        print(f"No songs in {SONGS_DIR.name}/ yet.")
        return

    library = load_json(LIBRARY_PATH, {"target_bpm": args.target_bpm, "songs": []})
    if library.get("target_bpm") != args.target_bpm:
        print(f"Target tempo changed to {args.target_bpm} BPM, so every song gets redone.")
        library = {"target_bpm": args.target_bpm, "songs": []}
    old = {s["src_file"]: s for s in library["songs"]}
    credits = load_json(CREDITS_PATH, {})
    overrides = load_json(OVERRIDES_PATH, {})

    songs = []
    for path in files:
        cached = old.get(path.name)
        if (cached and not args.force and cached.get("src_mtime") == path.stat().st_mtime
                and cached.get("fix", {}) == overrides.get(path.name, {})):
            songs.append(cached)
            continue
        print(f"Prepping {path.name} ...")
        try:
            songs.append(prep_song(path, args.target_bpm, args.max_stretch, credits))
        except ModuleNotFoundError as e:
            sys.exit(f"\nMissing Python package '{e.name}' for the Python running this script "
                     f"({sys.executable}).\nInstall into this same Python with:\n"
                     f"  {sys.executable} -m pip install -r requirements.txt")
        except Exception as e:
            print(f"  ! couldn't read this file ({e}). For .m4a files, make sure ffmpeg is installed.")

    # remove prepped files whose source song was deleted
    keep = {s.get("file") for s in songs}
    for s in old.values():
        if s.get("file") and s["file"] not in keep and (ROOT / s["file"]).exists():
            (ROOT / s["file"]).unlink()

    songs.sort(key=lambda s: (s["artist"].lower(), s["title"].lower()))
    library = {"target_bpm": args.target_bpm, "songs": songs}
    save_json(LIBRARY_PATH, library)
    print_library(library)


# --------------------------------------------------------------------------
# Jamendo download
# --------------------------------------------------------------------------

def run_jamendo(args):
    import requests
    client_id = args.client_id or os.environ.get("JAMENDO_CLIENT_ID")
    if not client_id:
        sys.exit("Needs a Jamendo client ID: get one free at https://devportal.jamendo.com, then\n"
                 "  export JAMENDO_CLIENT_ID=your_id     (or pass --client-id your_id)")

    SONGS_DIR.mkdir(exist_ok=True)
    credits = load_json(CREDITS_PATH, {})
    r = requests.get("https://api.jamendo.com/v3.0/tracks/", timeout=30, params={
        "client_id": client_id,
        "format": "json",
        "limit": min(200, args.limit * 3),        # ask for extra: some artists don't allow downloads
        "fuzzytags": " ".join(args.tags),          # any of the tags
        "speed": " ".join(args.speed),
        "order": "popularity_total",
        "include": "musicinfo licenses",
        "audiodlformat": "mp32",
    })
    r.raise_for_status()
    data = r.json()
    if data.get("headers", {}).get("status") != "success":
        sys.exit(f"Jamendo said: {data.get('headers', {}).get('error_message', 'unknown error')}")

    got = 0
    for t in data.get("results", []):
        if got >= args.limit:
            break
        if not t.get("audiodownload_allowed") or not t.get("audiodownload"):
            continue
        name = re.sub(r'[\\/:*?"<>|]', "", f"{t['artist_name']} - {t['name']} [jamendo {t['id']}].mp3")
        dest = SONGS_DIR / name
        if dest.exists():
            continue
        print(f"Downloading {t['artist_name']} – {t['name']}")
        audio = requests.get(t["audiodownload"], timeout=120)
        audio.raise_for_status()
        dest.write_bytes(audio.content)
        credits[name] = {"artist": t["artist_name"], "title": t["name"],
                         "license": t.get("license_ccurl"), "url": t.get("shareurl")}
        got += 1

    save_json(CREDITS_PATH, credits)
    print(f"Downloaded {got} new track(s). Artist credits are saved in {CREDITS_PATH.relative_to(ROOT)}.")
    if not args.no_prep:
        run_prep(args)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def run_check(args):
    """Writes checks/<song>.wav: the start of the prepped song with a click on every beat
    (a higher click on the first beat of each bar). If the clicks sit on the kick drum,
    the song is ready to mix. If not, fix it in overrides.json."""
    import soundfile as sf
    library = load_json(LIBRARY_PATH, {"songs": []})
    songs = [s for s in library["songs"] if s.get("status") == "ready"
             and args.name.lower() in f"{s['title']} {s['artist']}".lower()]
    if not songs:
        sys.exit("No prepped songs match that name. Run `python prep.py` first.")
    CHECKS_DIR.mkdir(exist_ok=True)
    t = np.arange(int(0.03 * SR)) / SR
    for s in songs:
        audio, _ = sf.read(ROOT / s["file"], frames=int(args.seconds * SR), dtype="float32", always_2d=True)
        audio = audio * 0.7
        beat = s["first_beat"]
        while beat * SR < len(audio):
            bar_start = abs(((beat - s["first_downbeat"]) / s["beat_period"]) % 4) < 0.01 or \
                        abs(((beat - s["first_downbeat"]) / s["beat_period"]) % 4 - 4) < 0.01
            click = np.sin(2 * np.pi * (2000 if bar_start else 1000) * t) * np.exp(-t * 150)
            click *= 0.6 if bar_start else 0.35
            i = int(beat * SR)
            seg = audio[i:i + len(click)]
            seg += click[:len(seg), None]
            beat += s["beat_period"]
        out = CHECKS_DIR / f"{s['id']}.wav"
        sf.write(out, np.clip(audio, -1, 1), SR, subtype="PCM_16")
        print(f"{s['title']}: {out.relative_to(ROOT)}")
    print("\nListen: each click should land right on the kick drum, and the high click on beat 1 of the bar.\n"
          "If they're off, add a fix to overrides.json (see the top of prep.py) and run `python prep.py` again.")
    if sys.platform == "darwin" and len(songs) == 1:
        import subprocess
        subprocess.run(["open", str(out)])


def print_library(library):
    songs = library["songs"]
    print(f"\nLibrary — everything stretched to {library['target_bpm']} BPM")
    print(f"{'':2}{'Title':34}{'Artist':24}{'Orig BPM':>9}{'Stretch':>9}")
    for s in songs:
        mark = "✓" if s.get("status") == "ready" else "✗"
        change = f"{(s['stretch'] - 1) * 100:+.1f}%"
        print(f"{mark} {s['title'][:33]:34}{s['artist'][:23]:24}{s['original_bpm']:>9.1f}{change:>9}")
    skipped = [s for s in songs if s.get("status") != "ready"]
    ready = len(songs) - len(skipped)
    print(f"\n{ready} ready", end="")
    if skipped:
        print(f", {len(skipped)} skipped (✗ = too far from {library['target_bpm']} BPM to sound good)")
    else:
        print()


def main():
    parser = argparse.ArgumentParser(description="Prep songs for D JSON.")
    parser.add_argument("--target-bpm", type=float, default=128, help="shared tempo (default 128)")
    parser.add_argument("--max-stretch", type=float, default=0.08,
                        help="largest tempo change allowed, as a fraction (default 0.08 = 8%%)")
    parser.add_argument("--force", action="store_true", help="re-prep every song")
    sub = parser.add_subparsers(dest="command")

    jam = sub.add_parser("jamendo", help="download Creative Commons tracks from Jamendo, then prep")
    jam.add_argument("--tags", nargs="+", default=["house"], help="e.g. house electronic dance")
    jam.add_argument("--speed", nargs="+", default=["medium", "high"],
                     choices=["verylow", "low", "medium", "high", "veryhigh"])
    jam.add_argument("--limit", type=int, default=10, help="how many tracks to download")
    jam.add_argument("--client-id", help="your Jamendo client ID (or set JAMENDO_CLIENT_ID)")
    jam.add_argument("--no-prep", action="store_true", help="download only")

    sub.add_parser("list", help="show the library")
    chk = sub.add_parser("check", help="make a preview with a click on every beat, to check the beat grid")
    chk.add_argument("name", nargs="?", default="", help="part of a song title (default: every song)")
    chk.add_argument("--seconds", type=float, default=40, help="length of each preview")
    args = parser.parse_args()

    if args.command == "jamendo":
        run_jamendo(args)
    elif args.command == "check":
        run_check(args)
    elif args.command == "list":
        print_library(load_json(LIBRARY_PATH, {"target_bpm": args.target_bpm, "songs": []}))
    else:
        run_prep(args)


if __name__ == "__main__":
    main()
