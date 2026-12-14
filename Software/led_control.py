"""SK6812 addressable LED control (GPIO12 / PWM0_0).

9-LED chain: index 0-3 battery, 4 WiFi, 5 Bluetooth (status LEDs, driven via
set_status), 6-8 button LEDs (BUTTON_LEDS: off/static/battery modes + colour
presets apply only to these). Button mapping: 6 = Play/Pause, 7 = Shuffle, 8 = Stop.

Needs root (sudo) to run - the underlying rpi_ws281x library uses PWM+DMA which
requires direct hardware access. Run this module (or anything importing it) with
sudo, or set up a small systemd service running as root for the real player.
"""
import time

import board
import neopixel

NUM_LEDS = 9
BUTTON_LEDS = range(6, 9)
# Brightness steps 1-5 -> PWM scale. Exponential, since the eye is log-ish: the old
# linear step/5 made level 1 (20 %) far too bright. Max capped at 45 %. Tune on device.
BRIGHTNESS_SCALE = (0.02, 0.05, 0.10, 0.22, 0.45)
PIN = board.D12

MODE_OFF = "off"
MODE_STATIC = "static"
MODE_BATTERY = "battery"

# ponytail: a handful of curated presets instead of a full HSV colour-wheel UI -
# picking an exact hue via 3 buttons + a knob is fiddly on a tiny screen, a preset
# cycle (stepper in Settings) is much faster to use. Add more here if needed.
COLOR_PRESETS = [
    (255, 255, 255),  # weiss
    (51, 225, 176),  # accent-tuerkis (passend zur UI)
    (255, 97, 87),  # rot
    (47, 140, 255),  # blau
    (255, 176, 32),  # orange
    (139, 124, 246),  # violett
]


class LEDController:
    def __init__(self, num_leds=NUM_LEDS, pin=PIN):
        self._pixels = neopixel.NeoPixel(pin, num_leds, brightness=1.0, auto_write=False)
        self.mode = MODE_OFF
        self.color = COLOR_PRESETS[0]
        self.brightness = 3  # 1-5 stepper, matches display brightness UX

    def _apply_brightness(self, rgb):
        scale = BRIGHTNESS_SCALE[max(1, min(5, self.brightness)) - 1]
        return tuple(int(c * scale) for c in rgb)

    def refresh(self, battery_pct=None):
        """Push the current mode/color/brightness to the strip. Call after any change,
        and periodically (e.g. once/sec) while mode == MODE_BATTERY so the indicator
        tracks the live charge level."""
        n = len(BUTTON_LEDS)
        if self.mode == MODE_BATTERY:
            pct = battery_pct if battery_pct is not None else 0
            lit = round(n * pct / 100)
            on = self._apply_brightness((0, 200, 90) if pct > 20 else (220, 60, 40))
            colors = [on if k < lit else (0, 0, 0) for k in range(n)]
        elif self.mode == MODE_STATIC:
            colors = [self._apply_brightness(self.color)] * n
        else:
            colors = [(0, 0, 0)] * n
        for i, c in zip(BUTTON_LEDS, colors):
            self._pixels[i] = c
        self._pixels.show()

    def set_status(self, frame):
        """Set LEDs 0-5 from a list of 6 RGB tuples that are ALREADY brightness-scaled
        (caller applies _apply_brightness). Takes effect on the next refresh()."""
        for i, c in enumerate(frame):
            self._pixels[i] = c

    def off(self):
        self.mode = MODE_OFF
        for i in range(NUM_LEDS):
            self._pixels[i] = (0, 0, 0)
        self.refresh()


def demo():
    """Self-check: cycle through the presets for a few seconds each. Requires real
    hardware and root (sudo python3 led_control.py)."""
    leds = LEDController()
    leds.mode = MODE_STATIC
    for color in COLOR_PRESETS:
        leds.color = color
        leds.refresh()
        print(f"color={color}")
        time.sleep(2)
    leds.off()


if __name__ == "__main__":
    demo()
