"""
D JSON — audio engine
=====================

The sound of D JSON: two decks, a crossfader with an automatic bass swap,
house drum layers and three live effects. It doesn't care what drives it:
today the virtual deck (virtual_deck.py) calls these methods, and later the
ESP32 will call the very same ones over USB.

Every song was prepped to the same tempo (see prep.py), so two decks stay
locked together as long as they start on the same beat of the bar.

Controls (all safe to call from another thread while audio is playing):
    load(side, path, meta)     put a song on deck "L" or "R", synced to the other deck
    set_crossfader(x)          0.0 = all L, 1.0 = all R
    set_layers(n)              0-3 house drum layers (kick / + hats / + claps)
    set_fx(name, on)           "drop", "echo", "sweep"
    set_riser(amount)          0.0-1.0 hand riser: build tension as the hand gets closer;
                               pull the hand away after a big build and it drops on the beat
    auto_blend(bars=16)        glide the crossfader to the other deck on the beat
    jump(side, fraction)       move a deck to another spot, keeping it on the beat
    toggle_play()
    render(n)                  -> the next n stereo samples (called by the sound card)
"""

import threading

import numpy as np
from scipy import signal

SR = 44100
XOVER_HZ = 200          # below this is "bass", swapped at the middle of the crossfader
DRUM_GAIN = 0.55
FX_NAMES = ("drop", "echo", "sweep")
LAYER_NAMES = ("off", "kick", "kick + hats", "kick + hats + claps")
RISER_DROP_AT = 0.5     # a build at least this big drops when the hand pulls away


def _lr4(kind, fc):
    """Linkwitz-Riley crossover filter: the low and high halves add back up to the original."""
    sos = signal.butter(2, fc, kind, fs=SR, output="sos")
    return np.vstack([sos, sos])


LOW_SOS = _lr4("lowpass", XOVER_HZ)
HIGH_SOS = _lr4("highpass", XOVER_HZ)


def _ramp(start, end, n):
    """Change a volume smoothly across one block, so nothing clicks."""
    if start == end:
        return start
    return np.linspace(start, end, n, endpoint=False, dtype=np.float32)[:, None]


# --------------------------------------------------------------------------
# House drums, generated in code (no sample files needed)
# --------------------------------------------------------------------------

def make_drum_layers(beat_len, seed=7):
    """Returns 3 loops, each 2 bars long: kick, hi-hats, claps."""
    rng = np.random.default_rng(seed)
    loop_len = int(round(8 * beat_len))
    layers = np.zeros((3, loop_len), dtype=np.float32)

    def place(layer, hit, at):
        i = int(round(at))
        j = min(loop_len, i + len(hit))
        layers[layer, i:j] += hit[: j - i]
        if i + len(hit) > loop_len:                     # wrap round to the start of the loop
            layers[layer, : i + len(hit) - loop_len] += hit[j - i:]

    t = np.arange(int(0.35 * SR)) / SR
    kick = np.sin(2 * np.pi * np.cumsum(48 + 110 * np.exp(-t * 35)) / SR) * np.exp(-t * 9)
    kick[:40] *= np.linspace(0, 1, 40)

    n = int(0.09 * SR)
    hat = rng.normal(0, 1, n)
    hat = signal.sosfilt(signal.butter(4, 7000, "highpass", fs=SR, output="sos"), hat)
    hat *= np.exp(-np.arange(n) / SR * 45) * 0.35
    tick = hat[: int(0.03 * SR)] * np.exp(-np.arange(int(0.03 * SR)) / SR * 120) * 0.35

    n = int(0.25 * SR)
    noise = signal.sosfilt(signal.butter(2, [900, 2500], "bandpass", fs=SR, output="sos"),
                           rng.normal(0, 1, n))
    env = np.zeros(n)
    for k, d in enumerate([0, 0.011, 0.022]):           # a clap is a few hands, slightly apart
        s = int(d * SR)
        env[s:] += np.exp(-np.arange(n - s) / SR * (60 if k < 2 else 18))
    clap = noise * env * 0.45

    for b in range(8):                                   # 8 beats = 2 bars
        place(0, kick * 0.9, b * beat_len)
        place(1, hat, b * beat_len + beat_len / 2)       # open hat on the off-beat
        for s in (1, 3):
            place(1, tick, b * beat_len + s * beat_len / 4)
        if b % 2 == 1:                                   # claps on 2 and 4
            place(2, clap, b * beat_len)
    return layers


def make_riser_sounds(seed=11):
    """A snare hit for the build-up roll, and the big impact for the drop. Both stereo."""
    rng = np.random.default_rng(seed)
    n = int(0.15 * SR)
    t = np.arange(n) / SR
    body = np.sin(2 * np.pi * 190 * t) * np.exp(-t * 28) * 0.5
    snap = signal.sosfilt(signal.butter(2, [1200, 6000], "bandpass", fs=SR, output="sos"),
                          rng.normal(0, 1, n)) * np.exp(-t * 32)
    snare = (body + snap) * 0.6
    snare = np.stack([snare, snare], axis=1).astype(np.float32)

    n = int(1.8 * SR)
    t = np.arange(n) / SR
    boom = np.sin(2 * np.pi * np.cumsum(38 + 45 * np.exp(-t * 6)) / SR) * np.exp(-t * 2.6)
    crash = signal.sosfilt(signal.butter(2, 3500, "highpass", fs=SR, output="sos"),
                           rng.normal(0, 1, (n, 2)), axis=0) * np.exp(-t * 2.2)[:, None] * 0.35
    impact = boom[:, None] * 0.9 + crash
    impact[:200] *= np.linspace(0, 1, 200)[:, None]
    return snare, impact.astype(np.float32)


# --------------------------------------------------------------------------
# Decks
# --------------------------------------------------------------------------

class Deck:
    def __init__(self, side):
        self.side = side
        self.audio = None           # float32, shape (samples, 2)
        self.meta = None            # this song's entry from library.json
        self.pos = 0
        self.playing = False
        self.reset_filters()
        self.g_low = self.g_high = 0.0

    def reset_filters(self):
        self.zi_low = np.zeros((LOW_SOS.shape[0], 2, 2))
        self.zi_high = np.zeros((HIGH_SOS.shape[0], 2, 2))

    @property
    def length(self):
        return 0 if self.audio is None else len(self.audio)

    def read(self, n):
        out = np.zeros((n, 2), dtype=np.float32)
        if not self.playing or self.audio is None:
            return out
        chunk = self.audio[self.pos:self.pos + n]
        out[:len(chunk)] = chunk
        self.pos += n
        if self.pos >= self.length:
            self.playing = False
        return out


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------

class Engine:
    def __init__(self, bpm=128.0):
        self.lock = threading.RLock()
        self.bpm = float(bpm)
        self.beat_len = 60.0 / self.bpm * SR       # samples per beat (not a whole number)
        self.bar_len = 4 * self.beat_len
        self.decks = {"L": Deck("L"), "R": Deck("R")}
        self.drums = make_drum_layers(self.beat_len)
        self.loop_len = self.drums.shape[1]

        self.xfade = 0.0
        self.layers = 0
        self.layer_gain = np.zeros(3)
        self.fx = {name: False for name in FX_NAMES}
        self.clock = 0.0            # samples played so far (never jumps)
        self.auto = None            # running auto-blend

        self.drop_end = None
        self.drum_drop_gain = 1.0
        self.cutoff = 20000.0
        self.zi_sweep = np.zeros((1, 2, 2))
        self.echo_len = int(round(0.75 * self.beat_len))     # dotted eighth: the classic DJ echo
        self.echo_buf = np.zeros((self.echo_len, 2), dtype=np.float32)
        self.echo_w = 0
        self.echo_send = 0.0
        self.stutter_len = int(round(0.25 * self.beat_len))  # a sixteenth note
        self.stutter_state = None
        self.stutter_buf = np.zeros((self.stutter_len, 2), dtype=np.float32)
        self.stutter_i = 0

        # hand riser (ultrasonic sensor)
        self.riser_target = 0.0     # where the hand is: 0 = no hand, 1 = right on the sensor
        self.riser = 0.0            # smoothed amount you hear
        self.riser_peak = 0.0       # biggest build since the hand arrived
        self.slam_at = None         # master clock time the drop lands (on the next beat)
        self.last_slam = -1e9
        self.noise_gain = 0.0
        self.zi_riser_hp = np.zeros((1, 2, 2))
        self.zi_noise = np.zeros((1, 2, 2))
        self.rng = np.random.default_rng(3)
        self.snare, self.impact = make_riser_sounds()
        self.oneshots = []          # sounds playing out: [samples, position]

    # ---------------- beat helpers ----------------

    def bar_phase(self, deck):
        """How many samples into its current bar a deck is."""
        start = deck.meta["first_downbeat"] * SR
        return (deck.pos - start) % self.bar_len

    def phase(self):
        """Samples into the current bar of the music you hear."""
        lead = self.lead()
        return self.bar_phase(lead) if lead else self.clock % self.bar_len

    def next_bar(self, extra_bars=0):
        """The master clock time of the next bar line (plus extra whole bars)."""
        return self.clock + (self.bar_len - self.phase()) + extra_bars * self.bar_len

    def deck_gains(self, x):
        """(low, high) gain for each deck at crossfader position x.
        Highs fade smoothly (equal power); the bass swaps over in the middle,
        so two basslines never play on top of each other."""
        hi_l, hi_r = np.cos(x * np.pi / 2), np.sin(x * np.pi / 2)
        lo_l = float(np.clip((0.6 - x) / 0.2, 0, 1))
        lo_r = float(np.clip((x - 0.4) / 0.2, 0, 1))
        return {"L": (lo_l, hi_l), "R": (lo_r, hi_r)}

    def lead(self):
        """The deck you hear most: the drums, effects and lights follow its beat."""
        gains = self.deck_gains(self.xfade)
        live = [d for d in self.decks.values() if d.playing and d.meta]
        if not live:
            return None
        return max(live, key=lambda d: gains[d.side][1])

    def other(self, side):
        return self.decks["R" if side == "L" else "L"]

    def idle_side(self):
        """The deck you can't hear right now, where the next song should go."""
        return "R" if self.xfade < 0.5 else "L"

    # ---------------- controls ----------------

    def load(self, side, audio, meta):
        with self.lock:
            deck = self.decks[side]
            deck.audio, deck.meta = audio, meta
            deck.reset_filters()
            other = self.other(side)
            if other.playing and other.meta:
                # start on the same beat of the bar as the playing song, from this song's first bar
                deck.pos = int(round(meta["first_downbeat"] * SR + self.bar_phase(other)))
            else:
                deck.pos = 0
            deck.playing = True

    def jump(self, side, fraction):
        """Move a deck to a new spot, landing on the same beat of the bar it's on now
        (or the lead deck's, if the other deck is the one you hear)."""
        with self.lock:
            deck = self.decks[side]
            if deck.audio is None:
                return
            fd = deck.meta["first_downbeat"] * SR
            target = fraction * deck.length
            bar_start = target - ((target - fd) % self.bar_len)
            lead = self.lead()
            phase = self.bar_phase(lead if lead and lead is not deck else deck)
            deck.pos = int(round(max(0, bar_start + phase)))
            deck.reset_filters()
            deck.playing = True

    def set_crossfader(self, x):
        with self.lock:
            self.auto = None
            self.xfade = float(np.clip(x, 0, 1))

    def auto_blend(self, bars=16):
        """Glide the crossfader to the other side over `bars` bars, starting on the next bar."""
        with self.lock:
            self.auto = (self.next_bar(), self.xfade, 1.0 if self.xfade < 0.5 else 0.0, bars * self.bar_len)

    def set_layers(self, n):
        self.layers = int(np.clip(n, 0, 3))

    def set_fx(self, name, on):
        with self.lock:
            was = self.fx[name]
            self.fx[name] = on
            if on and not was:
                if name == "drop":       # cut the bass + drums until the bar after next, then slam back
                    self.drop_end = self.next_bar(extra_bars=1)
                if name == "stutter":
                    self.stutter_state, self.stutter_i = "rec", 0
            if name == "stutter" and not on:
                self.stutter_state = None

    def set_riser(self, amount):
        """Hand riser, 0.0-1.0. Closer hand = more tension. When the hand leaves after a
        big build, everything cuts out and slams back in on the next beat."""
        with self.lock:
            a = float(np.clip(amount, 0, 1))
            if a < 0.02 and self.riser_target >= 0.02 and self.slam_at is None:
                if self.riser_peak >= RISER_DROP_AT and self.lead():
                    to_beat = self.beat_len - (self.phase() % self.beat_len)
                    if to_beat < 0.1 * self.beat_len:       # too close to land cleanly: next beat
                        to_beat += self.beat_len
                    self.slam_at = self.clock + to_beat
                self.riser_peak = 0.0
            self.riser_target = a

    def toggle_play(self):
        with self.lock:
            loaded = [d for d in self.decks.values() if d.audio is not None and d.pos < d.length]
            any_playing = any(d.playing for d in loaded)
            for d in loaded:
                d.playing = not any_playing

    def status(self):
        """Everything the screen (or the ESP32) needs to show."""
        lead = self.lead()
        return {
            "xfade": self.xfade,
            "layers": self.layers,
            "fx": dict(self.fx),
            "beat": self.phase() / self.beat_len,     # 0.0-4.0 through the bar
            "auto": self.auto is not None,
            "riser": self.riser,
            "riser_target": self.riser_target,
            "dropping": self.slam_at is not None,
            "since_drop": (self.clock - self.last_slam) / SR,
            "lead": lead.side if lead else None,
            "decks": {s: {"title": d.meta["title"] if d.meta else None,
                          "artist": d.meta["artist"] if d.meta else None,
                          "pos": d.pos / SR, "length": d.length / SR, "playing": d.playing}
                      for s, d in self.decks.items()},
        }

    # ---------------- audio ----------------

    def render(self, n):
        with self.lock:
            return self._render(n)

    def _render(self, n):
        # crossfader automation
        if self.auto:
            start, x0, x1, dur = self.auto
            if self.clock >= start:
                f = min(1.0, (self.clock - start) / dur)
                self.xfade = x0 + (x1 - x0) * (0.5 - 0.5 * np.cos(np.pi * f))   # ease in and out
                if f >= 1.0:
                    self.auto = None

        lead = self.lead()
        ph0 = self.phase()                      # where in the bar this block starts

        # HAND RISER: follow the hand smoothly. After a pull-away the build freezes (noise and
        # roll stop, the music stays thinned out) until the next beat, then everything slams back
        slam_now = self.slam_at is not None and self.clock + n > self.slam_at
        gap = self.slam_at is not None and not slam_now
        if slam_now:
            self.riser = 0.0                    # the filter snaps open on the beat
        elif self.slam_at is None:
            # rises quickly with the hand; falls slowly, so a quick pull-away keeps the
            # tension right up to the drop (a slow pull-away still eases it off)
            tau = 0.12 if self.riser_target > self.riser else 0.6
            self.riser += (self.riser_target - self.riser) * min(1.0, n / (tau * SR))
            self.riser_peak = max(self.riser_peak, self.riser)
        r = self.riser
        if slam_now:                            # THE DROP: the impact lands right on the beat
            self.oneshots.append([self.impact, -int(self.slam_at - self.clock)])
            self.last_slam = self.slam_at
            self.slam_at = None
            self.zi_riser_hp[:] = 0

        drop = self.drop_end is not None and self.clock < self.drop_end
        if self.drop_end is not None and not drop:
            self.drop_end = None

        # songs
        gains = self.deck_gains(self.xfade)
        songs = np.zeros((n, 2), dtype=np.float32)
        for side, deck in self.decks.items():
            raw = deck.read(n)
            lo_t, hi_t = gains[side]
            if drop:
                lo_t = 0.0
            if deck.audio is None or (not deck.playing and not raw.any()):
                deck.g_low, deck.g_high = lo_t, hi_t
                continue
            low, deck.zi_low = signal.sosfilt(LOW_SOS, raw, axis=0, zi=deck.zi_low)
            high, deck.zi_high = signal.sosfilt(HIGH_SOS, raw, axis=0, zi=deck.zi_high)
            songs += low * _ramp(deck.g_low, lo_t, n) + high * _ramp(deck.g_high, hi_t, n)
            deck.g_low, deck.g_high = lo_t, hi_t

        # SWEEP: low-pass filter glides down over 2 beats while held, back up when released
        if self.fx["sweep"]:
            self.cutoff = max(250.0, self.cutoff * (250 / 20000) ** (n / (2 * self.beat_len)))
        else:
            self.cutoff = min(20000.0, self.cutoff * (20000 / 250) ** (n / (0.5 * self.beat_len)))
        if self.cutoff < 18000:
            sos = signal.butter(2, self.cutoff, "lowpass", fs=SR, output="sos")
            songs, self.zi_sweep = signal.sosfilt(sos, songs, axis=0, zi=self.zi_sweep)
        else:
            self.zi_sweep[:] = 0

        # riser: the music thins out (bass first) as the hand gets closer
        if r > 0.01:
            sos = signal.butter(2, 20 * (1200 / 20) ** r, "highpass", fs=SR, output="sos")
            songs, self.zi_riser_hp = signal.sosfilt(sos, songs, axis=0, zi=self.zi_riser_hp)
        else:
            self.zi_riser_hp[:] = 0

        # drum layers, locked to the bars of the deck you hear
        start = (lead.pos - n - lead.meta["first_downbeat"] * SR) if lead and lead.playing else self.clock
        if lead and not lead.playing:
            start = self.clock
        idx = (int(round(start)) + np.arange(n)) % self.loop_len
        target = (np.arange(3) < self.layers).astype(float) * (0.0 if drop else 1.0)
        target[0] *= max(0.0, 1.0 - 1.4 * r)   # the kick fades out during a big build
        drums = np.zeros(n, dtype=np.float32)
        for k in range(3):
            if target[k] or self.layer_gain[k]:
                g = _ramp(self.layer_gain[k], target[k], n)
                drums += self.drums[k, idx] * (g[:, 0] if isinstance(g, np.ndarray) else g)
            self.layer_gain[k] = target[k]
        mix = songs + DRUM_GAIN * drums[:, None]

        # riser: rising white noise + a snare roll that speeds up (quarters -> 32nds)
        noise_t = 0.0 if gap else 0.22 * r ** 1.5
        if noise_t or self.noise_gain:
            noise = self.rng.normal(0, 1, (n, 2)).astype(np.float32)
            sos = signal.butter(2, 400 * (9000 / 400) ** r, "highpass", fs=SR, output="sos")
            noise, self.zi_noise = signal.sosfilt(sos, noise, axis=0, zi=self.zi_noise)
            mix = mix + noise * _ramp(self.noise_gain, noise_t, n)
        self.noise_gain = noise_t
        if r > 0.15 and not gap and lead:
            div = 1 if r < 0.45 else 2 if r < 0.75 else 4 if r < 0.92 else 8
            step = self.beat_len / div
            at = (step - ph0 % step) % step
            while at < n:
                self.oneshots.append([self.snare * (0.3 + 0.6 * r), -int(at)])
                at += step
        if self.oneshots:
            keep = []
            for shot in self.oneshots:
                snd, i = shot
                dst, src = max(0, -i), max(0, i)
                take = min(n - dst, len(snd) - src)
                if take > 0:
                    mix[dst:dst + take] += snd[src:src + take]
                shot[1] = i + n
                if shot[1] < len(snd):
                    keep.append(shot)
            self.oneshots = keep

        # STUTTER: grab a sixteenth note, then repeat it while held
        if self.stutter_state == "rec":
            take = min(n, self.stutter_len - self.stutter_i)
            self.stutter_buf[self.stutter_i:self.stutter_i + take] = mix[:take]
            self.stutter_i += take
            if self.stutter_i >= self.stutter_len:
                fade = np.linspace(0, 1, 64, dtype=np.float32)[:, None]
                self.stutter_buf[:64] *= fade
                self.stutter_buf[-64:] *= fade[::-1]
                self.stutter_state, self.stutter_i = "loop", 0
        elif self.stutter_state == "loop":
            i = (self.stutter_i + np.arange(n)) % self.stutter_len
            mix = self.stutter_buf[i].copy()
            self.stutter_i = int((self.stutter_i + n) % self.stutter_len)

        # ECHO: dotted-eighth echo; the tail keeps ringing after you let go
        send_t = 0.6 if self.fx["echo"] else 0.0
        if send_t or self.echo_send or self.echo_buf.any():
            i = (self.echo_w + np.arange(n)) % self.echo_len
            wet = self.echo_buf[i].copy()
            self.echo_buf[i] = mix * _ramp(self.echo_send, send_t, n) + wet * 0.5
            self.echo_send = send_t
            self.echo_w = int((self.echo_w + n) % self.echo_len)
            mix = mix + wet * 0.8

        self.clock += n
        return np.tanh(mix * 0.95).astype(np.float32)   # gentle limiter: never clips
