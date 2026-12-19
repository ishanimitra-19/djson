/*
  D JSON — ESP32 firmware (LilyGO TTGO T-Display)
  ===============================================

  The deck's controls and screen. The music itself plays on the laptop
  (virtual_deck.py --port auto); this board reads the controls, sends them
  over USB, and shows what the laptop sends back.

  Controls -> laptop (one line each, fields split by |)
    NAV|1                 NEXT button: step to the next song (repeats while held)
    LOAD                  LOAD button: load that song on the beat
    X|-100..100           joystick left / right: slide the crossfader (0 = let go)
    LAYERS|0..3           beat dial (potentiometer): house drum layers
    FX|drop|1 ... FX|sweep|0   the 3 effect buttons, pressed (1) / released (0)
    HAND|0..100           ultrasonic sensor: how close your hand is (0 = no hand).
                          Closer builds tension; pull away after a big build to drop.

  Laptop -> board
    SEL|title|artist|bpm  the song the joystick is pointing at
    DECK|L or R|title|1/0 what's on each deck, and whether you can hear it
    XF|0..100             crossfader position
    BEAT|0..3             a new beat (0 = first beat of the bar), for the beat dot
    LAYERS|0..3           drum layers (if changed from the laptop keyboard)

  Library (Arduino Library Manager): TFT_eSPI (set up for the T-Display,
  as in Module 1).

  Wiring (see WIRING.md):
    Joystick  VRx -> G32   +5V pin -> 3V   GND -> GND   (VRy and SW aren't used)
    Song buttons (other leg to GND): NEXT -> G22   LOAD -> G25
    Beat dial potentiometer: middle pin -> G36, outer pins -> 3V and GND
    Buttons (other leg to GND): DROP -> G26   ECHO -> G27   SWEEP -> G17
    Ultrasonic sensor (HC-SR04): VCC -> 5V   GND -> GND   Trig -> G21
                                 Echo -> voltage divider -> G37
                                 (Echo sends 5V; the divider brings it down to ~3.3V)
*/

#include <TFT_eSPI.h>

// ---------------- pins ----------------
const int PIN_JOY_X = 32;
const int PIN_NEXT = 22;
const int PIN_LOAD = 25;
const int PIN_POT = 36;
const int NUM_BUTTONS = 3;
const int PIN_BUTTON[NUM_BUTTONS] = {26, 27, 17};
const char *FX_NAME[NUM_BUTTONS] = {"drop", "echo", "sweep"};
const int PIN_TRIG = 21;
const int PIN_ECHO = 37;

// ---------------- feel ----------------
const bool INVERT_X = false;      // flip if pushing right moves the crossfader left
const bool INVERT_POT = false;    // flip if turning the dial right removes drums
const int JOY_DEADZONE = 350;     // ignore small wobbles around the centre (out of ~2048)
const int HAND_NEAR_CM = 5;       // hand this close (or closer) = full build
const int HAND_FAR_CM = 35;       // hand this far = no build
const int HAND_LOST_CM = 45;      // farther than this (or nothing) = no hand
const int ECHO_THRESHOLD = 1200;  // analog reading (0-4095) that counts as echo "high", ~1V

// ---------------- colours (RGB565) ----------------
const uint16_t C_INK = 0x1083;
const uint16_t C_LINE = 0x398A;
const uint16_t C_PAPER = 0xF79F;
const uint16_t C_SOFT = 0xCE1B;
const uint16_t C_DIM = 0x7B92;
const uint16_t C_PINK = 0xFA75;
const uint16_t C_CYAN = 0x46BE;

TFT_eSPI tft = TFT_eSPI();
TFT_eSprite frame = TFT_eSprite(&tft);   // draw off-screen, then show in one go: no flicker

// ---------------- state from the laptop ----------------
String selTitle = "waiting for laptop...";
String selArtist = "run: python virtual_deck.py --port auto";
String selBpm = "";
String deckTitle[2] = {"", ""};
bool deckLive[2] = {false, false};
int xfade = 0;            // 0-100
int layers = 0;
int beatInBar = 0;
unsigned long lastBeatMs = 0;
unsigned long beatMs = 469;   // 128 BPM until we measure it
unsigned long lastMsgMs = 0;
bool screenDirty = true;

// ---------------- control state ----------------
int joyCenterX = 2048;
int joyMinX = 1200, joyMaxX = 2900;   // widened automatically as the stick is pushed
int lastXSent = 0;
unsigned long lastXSendMs = 0;
bool nextDown = false, loadDown = false;
unsigned long nextChangeMs = 0, loadChangeMs = 0, nextRepeatMs = 0;
int potLayer = -1;
int hand = 0;                 // 0-100, what we last sent
float handSmooth = 0;
int handMisses = 0;
int cmHistory[3] = {-1, -1, -1};
bool buttonDown[NUM_BUTTONS] = {false};
unsigned long buttonChangeMs[NUM_BUTTONS] = {0};
String inLine = "";

// =====================================================================

int readAvg(int pin, int samples) {
  long sum = 0;
  for (int i = 0; i < samples; i++) sum += analogRead(pin);
  return sum / samples;
}

void send(const String &msg) { Serial.println(msg); }

// Shorten text with "..." so it fits the given width.
String fit(const String &s, int font, int maxW) {
  if (frame.textWidth(s, font) <= maxW) return s;
  String t = s;
  while (t.length() > 1 && frame.textWidth(t + "...", font) > maxW) t.remove(t.length() - 1);
  return t + "...";
}

// Split "A|B|C" into parts. Returns how many it found.
int splitFields(const String &line, String *out, int maxParts) {
  int count = 0, start = 0;
  while (count < maxParts) {
    int bar = line.indexOf('|', start);
    if (bar < 0 || count == maxParts - 1) { out[count++] = line.substring(start); break; }
    out[count++] = line.substring(start, bar);
    start = bar + 1;
  }
  return count;
}

// ---------------- messages from the laptop ----------------
void handleLine(const String &line) {
  String f[4];
  int n = splitFields(line, f, 4);
  lastMsgMs = millis();
  if (f[0] == "SEL" && n >= 3) {
    selTitle = f[1]; selArtist = f[2]; selBpm = n >= 4 ? f[3] : "";
  } else if (f[0] == "DECK" && n >= 4) {
    int i = (f[1] == "L") ? 0 : 1;
    deckTitle[i] = f[2];
    deckLive[i] = f[3] == "1";
  } else if (f[0] == "XF" && n >= 2) {
    xfade = constrain(f[1].toInt(), 0, 100);
  } else if (f[0] == "LAYERS" && n >= 2) {
    layers = constrain(f[1].toInt(), 0, 3);
  } else if (f[0] == "BEAT" && n >= 2) {
    unsigned long now = millis();
    unsigned long gap = now - lastBeatMs;
    if (gap > 250 && gap < 1000) beatMs = (beatMs * 3 + gap) / 4;   // smooth tempo estimate
    lastBeatMs = now;
    beatInBar = f[1].toInt() % 4;
    return;                       // beats only change the lights, not the screen
  } else {
    return;
  }
  screenDirty = true;
}

void readSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      inLine.trim();
      if (inLine.length()) handleLine(inLine);
      inLine = "";
    } else if (c != '\r' && inLine.length() < 200) {
      inLine += c;
    }
  }
}

// ---------------- controls ----------------
void readJoystick() {
  unsigned long now = millis();
  int raw = readAvg(PIN_JOY_X, 8);
  // learn how far this joystick really goes each way (they're often lopsided)
  if (raw < joyMinX) joyMinX = raw;
  if (raw > joyMaxX) joyMaxX = raw;
  int x = raw - joyCenterX;

  // left / right: crossfader speed, -100..100 (each side scaled to its own full push)
  int xs = 0;
  if (abs(x) > JOY_DEADZONE) {
    int span = (x > 0 ? joyMaxX - joyCenterX : joyCenterX - joyMinX) - JOY_DEADZONE;
    xs = constrain((abs(x) - JOY_DEADZONE) * 100 / max(span, 1), 0, 100) * (x > 0 ? 1 : -1);
  }
  if (INVERT_X) xs = -xs;
  if (xs != 0 && (abs(xs - lastXSent) >= 5 || now - lastXSendMs > 100)) {
    send("X|" + String(xs)); lastXSent = xs; lastXSendMs = now;
  } else if (xs == 0 && lastXSent != 0) {
    send("X|0"); lastXSent = 0;
  }

}

void readSongButtons() {
  unsigned long now = millis();
  // NEXT: one song per tap; hold it to keep scrolling
  bool down = digitalRead(PIN_NEXT) == LOW;
  if (down != nextDown && now - nextChangeMs > 25) {
    nextDown = down; nextChangeMs = now;
    if (down) { send("NAV|1"); nextRepeatMs = now + 450; }
  } else if (nextDown && now >= nextRepeatMs) {
    send("NAV|1"); nextRepeatMs = now + 200;
  }
  // LOAD: put the picked song on the deck you can't hear, on the beat
  down = digitalRead(PIN_LOAD) == LOW;
  if (down != loadDown && now - loadChangeMs > 25) {
    loadDown = down; loadChangeMs = now;
    if (down) send("LOAD");
  }
}

void readPot() {
  int v = readAvg(PIN_POT, 16);
  if (INVERT_POT) v = 4095 - v;
  // 4 zones with a little overlap, so the layer doesn't flicker at a border
  int zone = constrain(v * 4 / 4096, 0, 3);
  if (potLayer < 0) { potLayer = zone; send("LAYERS|" + String(zone)); return; }
  int low = potLayer * 1024 - 80, high = (potLayer + 1) * 1024 + 80;
  if ((v < low || v > high) && zone != potLayer) {
    potLayer = zone;
    layers = zone;
    send("LAYERS|" + String(zone));
    screenDirty = true;
  }
}

void readButtons() {
  unsigned long now = millis();
  for (int i = 0; i < NUM_BUTTONS; i++) {
    bool down = digitalRead(PIN_BUTTON[i]) == LOW;
    if (down != buttonDown[i] && now - buttonChangeMs[i] > 15) {   // debounce
      buttonDown[i] = down; buttonChangeMs[i] = now;
      send(String("FX|") + FX_NAME[i] + "|" + (down ? "1" : "0"));
      screenDirty = true;
    }
  }
}

// Distance to the hand in cm, or -1 if nothing is there.
// Echo is read as an analog voltage, so the divider can be anything from ~1.5V to 3.3V
// (two equal resistors give ~2.5V, which is too close to the ESP32's digital "high" line).
int readCm() {
  digitalWrite(PIN_TRIG, LOW);
  delayMicroseconds(2);
  digitalWrite(PIN_TRIG, HIGH);
  delayMicroseconds(10);
  digitalWrite(PIN_TRIG, LOW);
  unsigned long t0 = micros();
  while (analogRead(PIN_ECHO) < ECHO_THRESHOLD) {      // wait for the echo pulse to start
    if (micros() - t0 > 6000) return -1;
  }
  unsigned long rise = micros();
  while (analogRead(PIN_ECHO) >= ECHO_THRESHOLD) {     // time how long it stays high
    if (micros() - rise > 5000) return -1;             // longer than ~85 cm: no hand
  }
  return (micros() - rise) / 58;
}

int median3(int a, int b, int c) {
  return max(min(a, b), min(max(a, b), c));
}

void readHand() {
  int cm = readCm();
  cmHistory[0] = cmHistory[1]; cmHistory[1] = cmHistory[2]; cmHistory[2] = cm;
  bool seen = cm > 0 && cm <= HAND_LOST_CM;
  if (!seen) {
    // need 3 misses in a row before we decide the hand is gone (the sensor glitches)
    if (++handMisses >= 3) handSmooth = 0;
  } else {
    handMisses = 0;
    int m = median3(cmHistory[0] < 0 ? cm : cmHistory[0], cmHistory[1] < 0 ? cm : cmHistory[1], cm);
    float target = constrain((HAND_FAR_CM - m) * 100.0 / (HAND_FAR_CM - HAND_NEAR_CM), 0, 100);
    handSmooth = handSmooth * 0.6 + target * 0.4;
  }
  int h = (int)(handSmooth + 0.5);
  if (handMisses >= 3) h = 0;
  if (abs(h - hand) >= 3 || (h == 0 && hand != 0) || (h == 100 && hand != 100)) {
    hand = h;
    send("HAND|" + String(hand));
    screenDirty = true;
  }
}

// ---------------- screen (240 x 135) ----------------
void drawScreen() {
  bool connected = millis() - lastMsgMs < 3000 && lastMsgMs != 0;
  frame.fillSprite(C_INK);
  frame.setTextDatum(TL_DATUM);

  frame.setTextColor(C_PINK, C_INK);
  frame.drawString("D JSON", 6, 4, 2);
  const char *layerName[4] = {"no drums", "kick", "kick+hats", "full beat"};
  frame.setTextColor(C_CYAN, C_INK);
  frame.setTextDatum(TR_DATUM);
  frame.drawString(layerName[layers], 234, 4, 2);
  for (int i = 0; i < NUM_BUTTONS; i++)     // little dots light up while an effect is held
    frame.fillCircle(84 + i * 12, 12, 3, buttonDown[i] ? (i % 2 ? C_CYAN : C_PINK) : C_LINE);

  frame.setTextDatum(TL_DATUM);
  frame.setTextColor(C_DIM, C_INK);
  frame.drawString(connected ? "NEXT" : "NOT CONNECTED", 6, 26, 1);
  if (hand > 0) {                               // hand riser meter
    int w = 150 * hand / 100;
    frame.drawRoundRect(84, 25, 150, 9, 4, C_LINE);
    frame.fillRoundRect(84, 25, max(w, 9), 9, 4, hand >= 50 ? C_PINK : C_CYAN);
    frame.setTextColor(C_DIM, C_INK);
    frame.setTextDatum(TR_DATUM);
    frame.drawString("RISE", 80, 26, 1);
    frame.setTextDatum(TL_DATUM);
  }
  frame.setTextColor(C_PAPER, C_INK);
  frame.drawString(fit(selTitle, 4, 228), 6, 36, 4);
  frame.setTextColor(C_SOFT, C_INK);
  String sub = selArtist + (selBpm.length() ? "  " + selBpm + " BPM" : "");
  frame.drawString(fit(sub, 2, 228), 6, 62, 2);

  for (int i = 0; i < 2; i++) {
    int y = 84 + i * 18;
    uint16_t c = i == 0 ? C_PINK : C_CYAN;
    frame.fillCircle(12, y + 7, 6, deckLive[i] ? c : C_LINE);
    frame.setTextColor(C_INK, deckLive[i] ? c : C_LINE);
    frame.setTextDatum(MC_DATUM);
    frame.drawString(i == 0 ? "L" : "R", 12, y + 8, 1);
    frame.setTextDatum(TL_DATUM);
    frame.setTextColor(deckLive[i] ? C_PAPER : C_DIM, C_INK);
    frame.drawString(fit(deckTitle[i].length() ? deckTitle[i] : String("-"), 2, 210), 24, y, 2);
  }

  // crossfader
  int x0 = 20, x1 = 220, y = 126;
  frame.fillRoundRect(x0, y - 2, x1 - x0, 4, 2, C_LINE);
  frame.drawFastVLine((x0 + x1) / 2, y - 5, 10, C_DIM);
  int kx = x0 + (x1 - x0) * xfade / 100;
  frame.fillRoundRect(kx - 5, y - 7, 10, 14, 3, xfade < 50 ? C_PINK : C_CYAN);
  frame.setTextColor(C_PINK, C_INK);
  frame.drawString("L", 6, y - 4, 1);
  frame.setTextColor(C_CYAN, C_INK);
  frame.drawString("R", 228, y - 4, 1);

  frame.pushSprite(0, 0);
}

// =====================================================================

void setup() {
  Serial.begin(115200);
  pinMode(PIN_NEXT, INPUT_PULLUP);
  pinMode(PIN_LOAD, INPUT_PULLUP);
  for (int i = 0; i < NUM_BUTTONS; i++) pinMode(PIN_BUTTON[i], INPUT_PULLUP);
  analogReadResolution(12);

  tft.init();
  tft.setRotation(1);
  frame.createSprite(240, 135);

  pinMode(PIN_TRIG, OUTPUT);
  digitalWrite(PIN_TRIG, LOW);
  pinMode(PIN_ECHO, INPUT);

  delay(200);
  joyCenterX = readAvg(PIN_JOY_X, 64);   // don't touch the joystick while it starts up
  // Only if the reading is clearly not a joystick (unplugged/unpowered), fall back to the middle.
  if (joyCenterX < 300 || joyCenterX > 3800) joyCenterX = 1900;
  joyMinX = joyCenterX - 600;             // starting guesses; real pushes widen these
  joyMaxX = joyCenterX + 600;
  send("READY");
}

void loop() {
  static unsigned long lastControls = 0, lastScreen = 0, lastHand = 0;
  unsigned long now = millis();
  readSerial();
  if (now - lastControls >= 10) { lastControls = now; readJoystick(); readSongButtons(); readPot(); readButtons(); }
  if (now - lastHand >= 40) { lastHand = now; readHand(); }
  if (now - lastScreen >= 50 && (screenDirty || now - lastScreen >= 1000)) {
    lastScreen = now; screenDirty = false; drawScreen();
  }
}
