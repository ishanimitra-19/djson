# D JSON - house remix deck

A handheld DJ deck that blends songs with beatmatched transitions and layers house drums on top. The ESP32 deck holds every control; the laptop only plays the sound.

![D JSON demo](docs/demo.gif)

## What it does
- **Beatmatched blends**: every song is pre-analyzed and time-stretched to 128 BPM, so two decks always line up bar for bar.
- **Crossfader** (joystick): slides between deck L and deck R, with a bass swap in the middle.
- **Beat dial** (potentiometer): adds house drums: off → kick → kick + hats → full beat.
- **Effects** (buttons): DROP, ECHO, SWEEP.
- **Hand riser** (ultrasonic sensor): bring your hand closer to build tension (rising noise, faster snare roll, bass fades out); pull it away fast to drop on the next beat.
- **Song picker**: NEXT steps through the library, LOAD puts the song on the silent deck in sync.

## Hardware
| Part | Pin |
|---|---|
| TTGO T-Display ESP32 | USB to laptop |
| Joystick VRx (crossfader) | G32 (powered from 3V) |
| Potentiometer (beat dial) | G36 |
| NEXT / LOAD buttons | G22 / G25 |
| DROP / ECHO / SWEEP buttons | G26 / G27 / G17 |
| HC-SR04 ultrasonic sensor | Trig G21, Echo G37 |

### Wiring diagram
![D JSON wiring diagram](docs/wiring.png)

Full pin-by-pin notes: [WIRING.md](WIRING.md)

## Run it
```
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
brew install rubberband ffmpeg
```
1. Put your own MP3s in `songs/` and run `python prep.py` (finds the tempo and beat grid, stretches to 128 BPM).
2. Upload `djson_deck/djson_deck.ino` to the T-Display (Arduino IDE, TFT_eSPI, upload speed 115200).
3. Close the Serial Monitor and run `python virtual_deck.py --port auto`.


## Files
| File | What it is |
|---|---|
| `prep.py` | Song analysis: tempo, beat grid, downbeat, time-stretch, loudness |
| `engine.py` | Real-time audio: two synced decks, crossfader, drums, effects, riser |
| `virtual_deck.py` | Laptop app: plays audio and talks to the deck over USB serial |
| `djson_deck/djson_deck.ino` | ESP32 firmware: reads controls, draws the screen |

Songs aren't included. Claude Opus 5.5 used to build. 
