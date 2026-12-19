#!/usr/bin/env python3
"""
D JSON — virtual deck
=====================

The whole D JSON on your laptop screen, to try blends before building the hardware.
It plays your prepped songs (library.json from prep.py) through the same audio
engine the real deck will use.

    python virtual_deck.py                 # keyboard and mouse
    python virtual_deck.py --port auto     # with the real D JSON deck plugged in over USB

Controls (they match the hardware)
----------------------------------
  ↓ / ↑      pick a song                          (NEXT button)
  Enter      load it on the deck you can't hear,  (LOAD button)
             starting on the beat
  ← →        crossfader, hold to slide            (joystick left / right)
  A          auto-blend to the other deck over 16 bars
  0-3, [ ]   beat dial: house drum layers         (potentiometer)
  Q W R      hold for DROP, ECHO, SWEEP           (the 3 effect buttons)
  H          hold to build the hand riser,        (ultrasonic sensor: hand closer)
             let go to drop on the next beat      (hand pulled away)
  Space      play / pause
  Mouse      click a song (click again to load), drag the crossfader,
             click a deck's waveform to jump, click the dial, hold the buttons
"""

import argparse
import json
import math
import os
import sys
import threading
import time
from pathlib import Path

import numpy as np

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame  # noqa: E402
import soundfile as sf

from engine import FX_NAMES, LAYER_NAMES, SR, Engine

ROOT = Path(__file__).resolve().parent
W, H = 1280, 780

INK = (18, 16, 28)
PANEL = (30, 26, 46)
LINE = (58, 51, 82)
PAPER = (245, 242, 250)
SOFT = (201, 194, 220)
DIM = (120, 112, 146)
PINK = (255, 79, 168)
CYAN = (71, 215, 245)

FX_KEYS = {pygame.K_q: "drop", pygame.K_w: "echo", pygame.K_r: "sweep"}
FX_KEY_LETTER = {"drop": "Q", "echo": "W", "sweep": "R"}
DECK_COLOR = {"L": PINK, "R": CYAN}


def clean(text):
    """The deck's little screen only has plain English letters, and | splits messages."""
    import unicodedata
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return text.replace("|", "/").strip()


class HardwareLink:
    """Talks to the D JSON deck (firmware/djson_deck) over USB.
    The deck sends its controls; we send back what to show on its screen and lights."""

    def __init__(self, app, port):
        import serial
        self.app = app
        self.port = self.find_port() if port == "auto" else port
        self.ser = serial.Serial(self.port, 115200, timeout=0.05)
        self.joy_x = 0.0            # -1..1 while the joystick is pushed left/right
        self.sent = {}
        self.heard_at = 0.0
        self.last_beat_sent = None
        self.next_heartbeat = 0.0
        threading.Thread(target=self.reader, daemon=True).start()

    @staticmethod
    def find_port():
        from serial.tools import list_ports
        ports = [p.device for p in list_ports.comports()]
        keys = ("usbserial", "wchusbserial", "slab_usb", "usbmodem", "ttyusb", "ttyacm")
        likely = [p for p in ports if any(k in p.lower() for k in keys)]
        likely.sort(key=lambda p: "/cu." not in p)      # on a Mac, /dev/cu.* is the right one
        if not likely:
            sys.exit("Couldn't find the D JSON deck. Is it plugged in (with a data cable)?\n"
                     f"Ports I can see: {', '.join(ports) or 'none'}. You can also pass --port /dev/cu.xxx")
        return likely[0]

    @property
    def connected(self):
        return time.time() - self.heard_at < 3.0

    def reader(self):
        e = self.app.engine
        while True:
            try:
                raw = self.ser.readline()
            except Exception:
                time.sleep(0.5)
                continue
            line = raw.decode("ascii", "ignore").strip()
            if not line:
                continue
            self.heard_at = time.time()
            f = line.split("|")
            if f[0] == "READY":                       # the deck just (re)started: resend everything
                self.sent = {}
            elif f[0] == "NAV" and len(f) > 1:
                self.app.selected = (self.app.selected + int(f[1])) % len(self.app.songs)
            elif f[0] == "LOAD":
                self.app.load_selected()
            elif f[0] == "X" and len(f) > 1:
                self.joy_x = int(f[1]) / 100
            elif f[0] == "LAYERS" and len(f) > 1:
                e.set_layers(int(f[1]))
            elif f[0] == "FX" and len(f) > 2 and f[1] in FX_NAMES:
                e.set_fx(f[1], f[2] == "1")
            elif f[0] == "HAND" and len(f) > 1:
                e.set_riser(int(f[1]) / 100)

    def write(self, key, line):
        """Send a line, but only if it changed since last time."""
        if self.sent.get(key) != line:
            self.sent[key] = line
            try:
                self.ser.write((line + "\n").encode("ascii", "ignore"))
            except Exception:
                pass

    def update(self, st):
        song = self.app.songs[self.app.selected]
        self.write("sel", f"SEL|{clean(song['title'])}|{clean(song['artist'])}|{song['original_bpm']:.0f}")
        gains = self.app.engine.deck_gains(st["xfade"])
        for side in ("L", "R"):
            d = st["decks"][side]
            live = int(d["playing"] and gains[side][1] > 0.05)
            self.write(side, f"DECK|{side}|{clean(d['title'] or '')}|{live}")
        self.write("layers", f"LAYERS|{st['layers']}")
        if time.time() > self.next_heartbeat:           # also tells the deck we're still here
            self.sent.pop("xf", None)
            self.next_heartbeat = time.time() + 1.0
        self.write("xf", f"XF|{round(st['xfade'] * 100)}")
        if any(d["playing"] for d in st["decks"].values()):
            beat = int(st["beat"]) % 4
            if beat != self.last_beat_sent:
                self.last_beat_sent = beat
                self.sent.pop("beat", None)
                self.write("beat", f"BEAT|{beat}")


def mix(c1, c2, t):
    return tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def fmt_time(sec):
    sec = max(0, int(sec))
    return f"{sec // 60}:{sec % 60:02d}"


class VirtualDeck:
    def __init__(self, silent=False, port=None):
        lib_path = ROOT / "library.json"
        if not lib_path.exists():
            sys.exit("No library.json yet. Run `python prep.py` first.")
        library = json.loads(lib_path.read_text())
        self.songs = [s for s in library["songs"] if s.get("status") == "ready"]
        if not self.songs:
            sys.exit("No ready songs in library.json. Run `python prep.py` first.")
        self.engine = Engine(library["target_bpm"])
        self.engine.error = None
        self.envelopes = {}            # song id -> waveform overview
        self.on_deck = {"L": None, "R": None}
        self.selected = 0
        self.scroll = 0
        self.message = "Pick a song with ↑ ↓ and press Enter to start."
        self.loading = False
        self.dragging = False
        self.mouse_fx = None
        self.kb_riser = 0.0             # H key: the keyboard stand-in for the hand
        self.silent = silent
        self.stream = None
        self.link = HardwareLink(self, port) if port else None

        pygame.display.init()           # not pygame.init(): sound goes through sounddevice instead
        pygame.font.init()
        pygame.display.set_caption("D JSON — virtual deck")
        self.screen = pygame.display.set_mode((W, H))
        names = "avenirnextcondensed,avenirnext,helveticaneue,helvetica,arial"
        self.f_logo = pygame.font.SysFont(names, 44, bold=True)
        self.f_big = pygame.font.SysFont(names, 24, bold=True)
        self.f_med = pygame.font.SysFont(names, 18, bold=True)
        self.f_txt = pygame.font.SysFont(names, 16)
        self.f_small = pygame.font.SysFont(names, 13, bold=True)

        # where things are on screen, for mouse clicks
        self.lib_rect = pygame.Rect(24, 100, 360, 590)
        self.deck_rects = {"L": pygame.Rect(408, 100, 848, 150), "R": pygame.Rect(408, 266, 848, 150)}
        self.wave_rects = {s: pygame.Rect(r.x + 24, r.y + 80, 800, 50) for s, r in self.deck_rects.items()}
        self.xf_x0, self.xf_x1, self.xf_y = 470, 1194, 470
        self.auto_rect = pygame.Rect(1104, 496, 152, 30)
        self.dial_c, self.dial_r = (520, 600), 46
        self.fx_c = {name: (782 + i * 140, 590) for i, name in enumerate(FX_NAMES)}

    # ---------------- audio ----------------

    def start_audio(self):
        if self.silent:
            def pump():          # no sound card: still run the engine in real time
                while True:
                    self.engine.render(1024)
                    time.sleep(1024 / SR)
            threading.Thread(target=pump, daemon=True).start()
            return
        import sounddevice as sd

        def callback(outdata, frames, _time, _status):
            try:
                outdata[:] = self.engine.render(frames)
            except Exception as e:          # keep the sound running, show the error
                outdata[:] = 0
                self.engine.error = repr(e)

        self.stream = sd.OutputStream(samplerate=SR, channels=2, dtype="float32",
                                      blocksize=1024, callback=callback)
        self.stream.start()

    # ---------------- actions ----------------

    def load_selected(self):
        if self.loading:
            return
        song = self.songs[self.selected]
        nothing_loaded = all(v is None for v in self.on_deck.values())
        side = "L" if nothing_loaded else self.engine.idle_side()
        self.loading = True
        self.message = f"Loading {song['title']}…"

        def work():
            try:
                audio, _ = sf.read(ROOT / song["file"], dtype="float32", always_2d=True)
                if song["id"] not in self.envelopes:
                    mono = np.abs(audio).mean(axis=1)
                    buckets = np.array_split(mono, 200)
                    env = np.array([b.max() if len(b) else 0 for b in buckets])
                    self.envelopes[song["id"]] = env / (env.max() + 1e-9)
                other = self.on_deck["R" if side == "L" else "L"]
                self.engine.load(side, audio, song)
                self.on_deck[side] = song
                if other and self.engine.other(side).playing:
                    arrow = "→" if side == "R" else "←"
                    self.message = (f"{song['title']} is on deck {side}, synced to {other['title']}. "
                                    f"Slide the crossfader {arrow} or press A.")
                else:
                    self.message = f"Playing {song['title']}. Pick the next song and press Enter."
            except Exception as e:
                self.message = f"Couldn't load {song['title']}: {e}"
            self.loading = False

        threading.Thread(target=work, daemon=True).start()

    def set_xf_from_mouse(self, mx):
        self.engine.set_crossfader((mx - self.xf_x0) / (self.xf_x1 - self.xf_x0))

    # ---------------- events ----------------

    def handle(self, ev):
        e = self.engine
        if ev.type == pygame.QUIT or (ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE):
            return False
        if ev.type == pygame.KEYDOWN:
            if ev.key == pygame.K_UP:
                self.selected = (self.selected - 1) % len(self.songs)
            elif ev.key == pygame.K_DOWN:
                self.selected = (self.selected + 1) % len(self.songs)
            elif ev.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self.load_selected()
            elif ev.key == pygame.K_SPACE:
                e.toggle_play()
            elif ev.key == pygame.K_a:
                e.auto_blend(16)
                self.message = "Auto-blend: 16 bars, starting on the next bar."
            elif pygame.K_0 <= ev.key <= pygame.K_3:
                e.set_layers(ev.key - pygame.K_0)
            elif ev.key == pygame.K_LEFTBRACKET:
                e.set_layers(e.layers - 1)
            elif ev.key == pygame.K_RIGHTBRACKET:
                e.set_layers(e.layers + 1)
            elif ev.key in FX_KEYS:
                e.set_fx(FX_KEYS[ev.key], True)
        elif ev.type == pygame.KEYUP and ev.key in FX_KEYS:
            e.set_fx(FX_KEYS[ev.key], False)
        elif ev.type == pygame.KEYUP and ev.key == pygame.K_h:
            self.kb_riser = 0.0
            e.set_riser(0.0)
        elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button in (1, 3):
            self.click(ev.pos, ev.button)
        elif ev.type == pygame.MOUSEBUTTONUP:
            self.dragging = False
            if self.mouse_fx:
                e.set_fx(self.mouse_fx, False)
                self.mouse_fx = None
        elif ev.type == pygame.MOUSEMOTION and self.dragging:
            self.set_xf_from_mouse(ev.pos[0])
        elif ev.type == pygame.MOUSEWHEEL:
            mx, my = pygame.mouse.get_pos()
            if math.dist((mx, my), self.dial_c) < self.dial_r + 20:
                e.set_layers(e.layers + (1 if ev.y > 0 else -1))
            elif self.lib_rect.collidepoint(mx, my):
                self.selected = int(np.clip(self.selected - ev.y, 0, len(self.songs) - 1))
        return True

    def click(self, pos, button):
        e = self.engine
        x, y = pos
        if self.lib_rect.collidepoint(pos):
            row = (y - self.lib_rect.y - 40) // 50 + self.scroll
            if 0 <= row < len(self.songs):
                if row == self.selected:      # click a selected song again to load it
                    self.load_selected()
                self.selected = row
            return
        for side, r in self.wave_rects.items():
            if r.collidepoint(pos) and self.on_deck[side]:
                e.jump(side, (x - r.x) / r.w)
                return
        if abs(y - self.xf_y) < 34 and self.xf_x0 - 30 < x < self.xf_x1 + 30:
            self.dragging = True
            self.set_xf_from_mouse(x)
            return
        if self.auto_rect.collidepoint(pos):
            e.auto_blend(16)
            self.message = "Auto-blend: 16 bars, starting on the next bar."
            return
        if math.dist(pos, self.dial_c) < self.dial_r + 14:
            e.set_layers((e.layers + (1 if button == 1 else -1)) % 4)
            return
        for name, c in self.fx_c.items():
            if math.dist(pos, c) < 36:
                e.set_fx(name, True)
                self.mouse_fx = name
                return

    # ---------------- drawing ----------------

    def text(self, s, font, color, pos, anchor="topleft", max_w=None):
        if max_w:
            while font.size(s)[0] > max_w and len(s) > 1:
                s = s[:-2] + "…"
        img = font.render(s, True, color)
        r = img.get_rect(**{anchor: pos})
        self.screen.blit(img, r)
        return r

    def draw_library(self, st):
        r = self.lib_rect
        pygame.draw.rect(self.screen, PANEL, r, border_radius=14)
        self.text("SONGS", self.f_small, PINK, (r.x + 20, r.y + 16))
        self.text("↑ ↓ pick · Enter load", self.f_small, DIM, (r.right - 20, r.y + 16), "topright")
        visible = 11
        if self.selected < self.scroll:
            self.scroll = self.selected
        elif self.selected >= self.scroll + visible:
            self.scroll = self.selected - visible + 1
        for i in range(self.scroll, min(len(self.songs), self.scroll + visible)):
            s = self.songs[i]
            y = r.y + 40 + (i - self.scroll) * 50
            row = pygame.Rect(r.x + 10, y, r.w - 20, 46)
            if i == self.selected:
                pygame.draw.rect(self.screen, LINE, row, border_radius=10)
                pygame.draw.rect(self.screen, PINK, row, 2, border_radius=10)
            badge_w = 0
            for side, song in self.on_deck.items():
                if song is s:
                    pygame.draw.circle(self.screen, DECK_COLOR[side], (row.right - 20, row.centery), 11)
                    self.text(side, self.f_small, INK, (row.right - 20, row.centery), "center")
                    badge_w = 30
            self.text(s["title"], self.f_med, PAPER, (row.x + 12, row.y + 5), max_w=row.w - 30 - badge_w)
            self.text(f"{s['artist']} · {s['original_bpm']:.0f} BPM", self.f_txt, SOFT,
                      (row.x + 12, row.y + 25), max_w=row.w - 30 - badge_w)

    def draw_deck(self, side, st):
        r = self.deck_rects[side]
        d = st["decks"][side]
        color = DECK_COLOR[side]
        gains = self.engine.deck_gains(st["xfade"])[side]
        live = d["playing"] and gains[1] > 0.05
        pygame.draw.rect(self.screen, PANEL, r, border_radius=14)
        if live:
            pygame.draw.rect(self.screen, color, r, 2, border_radius=14)
        pygame.draw.circle(self.screen, color, (r.x + 38, r.y + 40), 20)
        self.text(side, self.f_big, INK, (r.x + 38, r.y + 40), "center")
        song = self.on_deck[side]
        if not song:
            self.text("empty", self.f_big, DIM, (r.x + 72, r.y + 26))
            return
        self.text(d["title"], self.f_big, PAPER, (r.x + 72, r.y + 16), max_w=560)
        self.text(d["artist"], self.f_txt, SOFT, (r.x + 72, r.y + 46), max_w=560)
        state = "LIVE" if live else ("CUED" if d["playing"] else ("ENDED" if d["pos"] >= d["length"] - 0.1 else "PAUSED"))
        self.text(state, self.f_med, color if live else DIM, (r.right - 24, r.y + 16), "topright")
        self.text(f"-{fmt_time(d['length'] - d['pos'])}", self.f_txt, SOFT, (r.right - 24, r.y + 44), "topright")
        # volume meter (what you hear of this deck)
        pygame.draw.rect(self.screen, LINE, (r.right - 120, r.y + 66, 96, 6), border_radius=3)
        pygame.draw.rect(self.screen, color, (r.right - 120, r.y + 66, int(96 * gains[1]), 6), border_radius=3)
        # waveform overview
        wr = self.wave_rects[side]
        env = self.envelopes.get(song["id"])
        if env is not None:
            played = d["pos"] / max(d["length"], 1e-9)
            bw = wr.w / len(env)
            for i, v in enumerate(env):
                h = max(2, int(v * wr.h))
                c = color if (i + 0.5) / len(env) <= played else LINE
                pygame.draw.rect(self.screen, c, (wr.x + i * bw, wr.centery - h / 2, max(1, bw - 1), h))
            px = wr.x + played * wr.w
            pygame.draw.line(self.screen, PAPER, (px, wr.y - 4), (px, wr.bottom + 4), 2)

    def draw_crossfader(self, st):
        x0, x1, y = self.xf_x0, self.xf_x1, self.xf_y
        self.text("CROSSFADER", self.f_small, PINK, (408 + 24, 432))
        self.text("← →  or drag", self.f_small, DIM, (408 + 130, 432))
        pygame.draw.rect(self.screen, LINE, (x0, y - 4, x1 - x0, 8), border_radius=4)
        mid = (x0 + x1) / 2
        pygame.draw.line(self.screen, DIM, (mid, y - 14), (mid, y + 14), 2)
        self.text("bass swap", self.f_small, DIM, (mid, y + 18), "midtop")
        self.text("L", self.f_big, PINK, (x0 - 26, y), "center")
        self.text("R", self.f_big, CYAN, (x1 + 26, y), "center")
        kx = x0 + st["xfade"] * (x1 - x0)
        knob = pygame.Rect(0, 0, 30, 52)
        knob.center = (kx, y)
        pygame.draw.rect(self.screen, mix(PINK, CYAN, st["xfade"]), knob, border_radius=8)
        pygame.draw.line(self.screen, INK, (kx, y - 16), (kx, y + 16), 3)
        on = st["auto"]
        pygame.draw.rect(self.screen, CYAN if on else LINE, self.auto_rect, border_radius=15)
        self.text("AUTO-BLEND  (A)", self.f_small, INK if on else SOFT, self.auto_rect.center, "center")

    def draw_dial(self, st):
        cx, cy = self.dial_c
        n = st["layers"]
        angles = [-135, -45, 45, 135]
        pygame.draw.circle(self.screen, LINE, (cx, cy), self.dial_r + 14, 2)
        for i, a in enumerate(angles):
            px = cx + (self.dial_r + 24) * math.sin(math.radians(a))
            py = cy - (self.dial_r + 24) * math.cos(math.radians(a))
            pygame.draw.circle(self.screen, PINK if i <= n else LINE, (px, py), 4 + i)
        pygame.draw.circle(self.screen, PINK, (cx, cy), self.dial_r)
        a = math.radians(angles[n])
        pygame.draw.line(self.screen, INK, (cx + 12 * math.sin(a), cy - 12 * math.cos(a)),
                         (cx + (self.dial_r - 8) * math.sin(a), cy - (self.dial_r - 8) * math.cos(a)), 5)
        self.text("BEAT DIAL", self.f_small, PINK, (cx, cy + self.dial_r + 34), "midtop")
        self.text(LAYER_NAMES[n], self.f_txt, SOFT, (cx, cy + self.dial_r + 52), "midtop")
        self.text("0-3  [ ]", self.f_small, DIM, (cx, cy + self.dial_r + 72), "midtop")

    def draw_fx(self, st):
        for i, name in enumerate(FX_NAMES):
            cx, cy = self.fx_c[name]
            color = PINK if i % 2 == 0 else CYAN
            on = st["fx"][name]
            if on:
                pygame.draw.circle(self.screen, color, (cx, cy), 40, 3)
            pygame.draw.circle(self.screen, color if on else PANEL, (cx, cy), 32)
            pygame.draw.circle(self.screen, color, (cx, cy), 32, 3)
            self.text(FX_KEY_LETTER[name], self.f_big, INK if on else color, (cx, cy), "center")
            self.text(name.upper(), self.f_small, PAPER, (cx, cy + 46), "midtop")
        self.text("hold to use", self.f_small, DIM, (self.fx_c["echo"][0], 668), "midtop")

    def draw_riser(self, st):
        """The hand riser meter: fills up as the hand gets closer to the sensor."""
        x0, x1, y = 700, 1240, 722
        self.text("HAND RISER", self.f_small, PINK, (x0 - 24, y - 8), "midright")
        self.text("hold H", self.f_small, DIM, (x0 - 24, y + 8), "midright")
        pygame.draw.rect(self.screen, LINE, (x0, y - 9, x1 - x0, 18), border_radius=9)
        r = st["riser_target"] if st["dropping"] else st["riser"]
        if st["dropping"]:
            self.text("get ready...", self.f_med, PAPER, ((x0 + x1) / 2, y), "center")
        elif st["since_drop"] < 0.6:
            pygame.draw.rect(self.screen, PINK, (x0, y - 9, x1 - x0, 18), border_radius=9)
            self.text("DROP!", self.f_med, INK, ((x0 + x1) / 2, y), "center")
        elif r > 0.01:
            w = int((x1 - x0) * r)
            pygame.draw.rect(self.screen, mix(CYAN, PINK, r), (x0, y - 9, max(18, w), 18), border_radius=9)
            mark = x0 + (x1 - x0) * 0.5          # past this line, pulling away drops the beat
            pygame.draw.line(self.screen, PAPER, (mark, y - 13), (mark, y + 13), 2)

    def draw(self):
        st = self.engine.status()
        self.screen.fill(INK)
        self.text("D JSON", self.f_logo, PAPER, (24, 22))
        self.text(f"virtual deck · {self.engine.bpm:.0f} BPM", self.f_txt, SOFT, (200, 42))
        msg = self.engine.error or self.message
        self.text(msg, self.f_txt, PINK if self.engine.error else SOFT, (W - 24, 44), "topright", max_w=760)
        if self.link:
            ok = self.link.connected
            self.text(f"deck {'connected' if ok else 'not responding'} · {self.link.port}", self.f_small,
                      CYAN if ok else PINK, (W - 24, 18), "topright")
        self.draw_library(st)
        for side in ("L", "R"):
            self.draw_deck(side, st)
        self.draw_crossfader(st)
        self.draw_dial(st)
        self.draw_fx(st)
        self.draw_riser(st)
        self.text("↑↓ pick   Enter load   ← → crossfade   A auto-blend   0-3 beat dial   "
                  "Q W R effects   H riser   Space play/pause   Esc quit",
                  self.f_small, DIM, (W / 2, H - 18), "center")
        pygame.display.flip()

    # ---------------- main loop ----------------

    def run(self, screenshot=None, seconds=None, demo=False):
        self.start_audio()
        clock = pygame.time.Clock()
        start = time.time()
        if demo:
            self.demo()
        running = True
        while running:
            for ev in pygame.event.get():
                running = self.handle(ev) and running
            keys = pygame.key.get_pressed()
            step = clock.get_time() / 1000 * 0.45          # full sweep in ~2 s
            if keys[pygame.K_LEFT]:
                self.engine.set_crossfader(self.engine.xfade - step)
            if keys[pygame.K_RIGHT]:
                self.engine.set_crossfader(self.engine.xfade + step)
            if keys[pygame.K_h]:                        # H: build up over 2 bars
                bars2 = 8 * 60 / self.engine.bpm
                self.kb_riser = min(1.0, self.kb_riser + clock.get_time() / 1000 / bars2)
                self.engine.set_riser(self.kb_riser)
            if self.link:
                if self.link.joy_x:                     # joystick left/right slides the crossfader
                    self.engine.set_crossfader(self.engine.xfade + self.link.joy_x * step / 0.45 * 0.6)
                self.link.update(self.engine.status())
            self.draw()
            clock.tick(60)
            if seconds and time.time() - start > seconds:
                if screenshot:
                    pygame.image.save(self.screen, screenshot)
                running = False
        if self.stream:
            self.stream.stop()
        pygame.quit()

    def demo(self):
        """Scripted run used for testing: two songs, a blend and some effects."""
        def script():
            self.selected = 0
            self.load_selected()
            while self.loading:
                time.sleep(0.05)
            time.sleep(0.5)
            self.selected = 1
            self.load_selected()
            while self.loading:
                time.sleep(0.05)
            self.engine.set_layers(2)
            self.engine.set_crossfader(0.38)
            self.engine.set_fx("echo", True)
        threading.Thread(target=script, daemon=True).start()


def main():
    p = argparse.ArgumentParser(description="D JSON virtual deck")
    p.add_argument("--port", help="the D JSON deck's USB port, or 'auto' to find it")
    p.add_argument("--silent", action="store_true", help="run without sound (for testing)")
    p.add_argument("--screenshot", help=argparse.SUPPRESS)
    p.add_argument("--seconds", type=float, help=argparse.SUPPRESS)
    p.add_argument("--demo", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args()
    VirtualDeck(silent=a.silent, port=a.port).run(a.screenshot, a.seconds, a.demo)


if __name__ == "__main__":
    main()
