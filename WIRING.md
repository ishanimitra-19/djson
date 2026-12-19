# D JSON — wiring (TTGO T-Display ESP32)

Everything runs from the ESP32's USB cable. Every GND below can go to the breadboard's − rail, and every 3V to the + rail. Use **3V** (not 5V) for the joystick and the potentiometer:
the ESP32 can only read up to 3.3 V.

| Part | Part's pin | ESP32 pin | Notes |
|---|---|---|---|
| Joystick | GND | GND | |
| Joystick | +5V | **3V** | yes, 3V even though the pin says +5V |
| Joystick | VRx | G32 | left / right: crossfader |
| Joystick | VRy, SW | (nothing) | not used: you can unplug these two |
| NEXT button | one leg | G22 | other leg (the diagonal one) to GND: steps to the next song |
| LOAD button | one leg | G25 | other leg to GND: loads the song |
| Potentiometer (beat dial) | middle pin | G36 | |
| Potentiometer | outer pin 1 | 3V | |
| Potentiometer | outer pin 2 | GND | swap the outer pins if the dial feels backwards |
| DROP button | one leg | G26 | other leg (the diagonal one) to GND |
| ECHO button | one leg | G27 | other leg to GND |
| SWEEP button | one leg | G17 | other leg to GND |
| Ultrasonic sensor (HC-SR04) | VCC | **3V** | on 3V, Echo only sends 3.3V back, so no resistors needed |
| Ultrasonic sensor | GND | GND | |
| Ultrasonic sensor | Trig | G21 | |
| Ultrasonic sensor | Echo | G37 | straight in (only because VCC is on 3V) |

**Powering the sensor from 5V instead?** Then Echo sends 5V back, which is too much for the ESP32: put Echo through a voltage divider (Echo → resistor → G37, and G37 → a second resistor → GND). Two equal resistors work, because the code reads Echo as an analog voltage.

**Hand riser:** point the sensor up. Hover your hand 5–35 cm above it: closer = more build-up (rising noise, faster snare roll, the bass and kick thin out). After a big build (past halfway), pull your hand away fast: everything cuts out and **drops on the next beat**.

**Buttons:** a 12 × 12 mm button has 4 legs. Use two legs that are **diagonal** from each other: those are always
switched by the button. No resistors needed, the ESP32's internal pull-ups are switched on in the code.

**If a control feels backwards,** don't rewire: flip `INVERT_X` or `INVERT_POT` at the top of
`djson_deck.ino` and upload again.

## Build it one piece at a time
1. **No wiring yet.** Upload `djson_deck.ino`. The screen should say *NOT CONNECTED*.
2. **Close the Arduino Serial Monitor** (only one program can use the USB port), then on the laptop:
   `python virtual_deck.py --port auto`. The deck's screen should show the song you've picked, and the
   virtual deck's header should say *deck connected*.
3. **Joystick.** Left/right moves the crossfader.
4. **NEXT and LOAD buttons.** NEXT steps through the song list on both screens (hold it to scroll); LOAD puts the song on the silent deck.
5. **Potentiometer.** Turning it should change the beat dial on screen (no drums → kick → kick+hats → full beat).
6. **Effect buttons**, one at a time: hold each and listen.
7. **Ultrasonic sensor** last: in the Serial Monitor, hovering a hand above it prints `HAND|0`–`HAND|100`. With the virtual deck running, a "RISE" bar fills on the deck's screen and the build-up plays.

## Arduino setup
- Board: the same ESP32 board setting you used for the T-Display in Module 1.
- Library (Tools › Manage Libraries): **TFT_eSPI** (already set up for the T-Display in Module 1). The NeoPixel library isn't needed anymore.
