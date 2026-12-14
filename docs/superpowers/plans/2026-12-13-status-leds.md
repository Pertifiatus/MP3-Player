# Status-LEDs Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** LED 1–6 (Index 0–5) zeigen Akku, WLAN, BT und den Knopf-Modus, eingeblendet per Kipp-Geste mit flüssigem Dimmen.

**Architecture:** Reine Logik (Hüllkurven, Winkel, Zusammensetzen eines Frames, Statusdatei) in neuem, hardwarefreiem `Software/led_status.py`. `led_service.py` (root) liest IMU + Statusdatei mit ~50 Hz und rendert. `main.py` schreibt WLAN/BT-Zustand und Modus-Signal bei Änderung nach `/dev/shm/mp3player_leds.json`.

**Tech Stack:** Python 3.13, neopixel/rpi_ws281x, smbus2 (QMI8658A, MAX17048). Tests: `python3 test_<x>.py` (Projektstil: `__main__`-Runner, keine Frameworks).

**Spec:** `docs/superpowers/specs/2026-12-13-status-leds-design.md`

## Global Constraints

- Index 0–3 = Akku (LED 1–4), 4 = WLAN, 5 = BT, 6–8 = Tasten-LEDs; `NUM_LEDS = 9`.
- Kippwinkel φ: 0° liegend, 90° LEDs nach oben. Voll ab φ ≥ 60°, linear auf 0 bei φ = 20°. Auslösen: φ ≥ 60° für 1,0 s.
- Hüllkurve: Fade-in 0,15 s · Halten 2,0 s · Fade-out 1,0 s. Pulsperiode 1,5 s.
- Farben: WLAN (51,225,176), BT (47,140,255), Akku (0,200,90), Akku ≤ 25 % (220,60,40), Modus Lautstärke (255,204,0), Modus Titel-Sprung (10,132,255).
- Akku: LED n leuchtet bei SOC > (n−1)·25 %.
- `settings["led"]["enabled"] == False` → alle 9 LEDs aus; `brightness` (1–5) skaliert alles mit `/5`.
- Statusdatei nur in `/dev/shm` (keine SD-Schreiblast), atomar schreiben.
- Alle Winkel/Zeiten/Farben als Modulkonstanten oben in `led_status.py` (werden am Gerät getunt).

## Review Focus

- Statusdatei fehlt/kaputt (main.py noch nicht gestartet, halb geschrieben) → Service läuft weiter mit „alles aus“-Default, kein Absturz.
- IMU-I2C-Fehler im Service → letzter geglätteter Wert bleibt, kein Absturz.
- Wackeln an der 60°-Grenze → kein Flackern: Gate bleibt aktiv bis Level 0 (φ ≤ 20°).
- Gleiches `mode_cue.ts` zweimal gelesen → Signal läuft nur einmal (Startzeit wird beim ersten Sehen gemerkt, nicht neu gesetzt).
- Service-Start mit bereits bestehendem WLAN-Zustand → kein 2-s-Aufleuchten beim Booten (erster gelesener Zustand zählt nicht als Änderung).

---

### Task 1: Reine LED-Logik (`led_status.py`)

**Files:**
- Create: `Software/led_status.py`
- Test: `Software/test_led_status.py`

**Interfaces:**
- Produces:
  - Konstanten aus Global Constraints, plus `UP_VECTOR = (0.0, 0.0, 1.0)` (Platzhalter, Task 4 kalibriert), `STATUS_PATH = "/dev/shm/mp3player_leds.json"`, `DEFAULT_STATUS = {"wifi": "off", "bt": "off", "mode_cue": None}`.
  - `battery_leds(pct: float | None) -> int` (0–4)
  - `tilt_deg(accel: tuple[float, float, float], up=UP_VECTOR) -> float` — 90° − Winkel zwischen `accel` und `up`; Bereich −90…90.
  - `tilt_level(deg: float) -> float` (0–1)
  - `cue_level(elapsed: float) -> float` (0–1; 0 für elapsed < 0 oder ≥ Ende)
  - `pulse_level(t: float) -> float` (0–1, `0.5 - 0.5*cos(2π t / PULSE_PERIOD_S)`)
  - `wireless_status(enabled: bool, connected: bool, connecting: bool) -> str` (`"off"|"connecting"|"connected"`)
  - `class TiltGate: update(level: float, now: float) -> float`
  - `status_frame(*, battery_pct, wifi, bt, wifi_cue, bt_cue, tilt, mode_cue, now) -> list[tuple[int,int,int]]` — 6 Einträge, Helligkeit 1.0 (Skalierung macht der Service).
  - `write_status(status: dict, path=STATUS_PATH) -> None`, `read_status(path=STATUS_PATH) -> dict`

- [ ] **Step 1: Write the failing tests** in `test_led_status.py`

```python
def test_battery_leds():
    assert [battery_leds(p) for p in (None, 0, 1, 25, 26, 50, 51, 76, 100)] == [0, 0, 1, 1, 2, 2, 3, 4, 4]

def test_tilt_deg_and_level():
    assert abs(tilt_deg((0, 0, 1), up=(0, 0, 1)) - 90) < 0.01
    assert abs(tilt_deg((1, 0, 0), up=(0, 0, 1)) - 0) < 0.01
    assert tilt_level(90) == 1.0 and tilt_level(60) == 1.0
    assert tilt_level(20) == 0.0 and tilt_level(-30) == 0.0
    assert abs(tilt_level(40) - 0.5) < 1e-9

def test_cue_level_envelope():
    assert cue_level(-0.1) == 0.0
    assert abs(cue_level(0.075) - 0.5) < 1e-9
    assert cue_level(0.15) == 1.0 and cue_level(2.15) == 1.0
    assert abs(cue_level(2.65) - 0.5) < 1e-9
    assert cue_level(3.15) == 0.0

def test_wireless_status():
    assert wireless_status(False, True, True) == "off"
    assert wireless_status(True, False, True) == "connecting"
    assert wireless_status(True, True, False) == "connected"
    assert wireless_status(True, False, False) == "off"

def test_tilt_gate_needs_1s_hold_then_follows_level_until_zero():
    g = TiltGate()
    assert g.update(1.0, 0.0) == 0.0
    assert g.update(0.6, 0.5) == 0.0          # dip below full before 1s resets the hold timer
    assert g.update(1.0, 0.6) == 0.0          # hold restarts here
    assert g.update(1.0, 1.59) == 0.0         # not yet 1s
    assert g.update(1.0, 1.6) == 0.0          # just triggered: fade-in starts at 0
    assert g.update(1.0, 1.75) == 1.0         # fade-in (0.15s) done
    assert abs(g.update(0.5, 2.0) - 0.5) < 1e-9  # follows tilt, no re-trigger needed
    assert g.update(0.0, 2.1) == 0.0          # hits 0 -> deactivates
    assert g.update(0.5, 2.2) == 0.0          # needs a new 1s hold

def test_status_frame_tilt_shows_battery_and_wireless():
    f = status_frame(battery_pct=60, wifi="connected", bt="off", wifi_cue=0.0, bt_cue=0.0,
                     tilt=1.0, mode_cue=None, now=0.0)
    assert f[:4] == [(0, 200, 90)] * 3 + [(0, 0, 0)]
    assert f[4] == (51, 225, 176) and f[5] == (0, 0, 0)

def test_status_frame_battery_hidden_without_tilt_but_wireless_cue_shows():
    f = status_frame(battery_pct=100, wifi="off", bt="connected", wifi_cue=0.0, bt_cue=1.0,
                     tilt=0.0, mode_cue=None, now=0.0)
    assert f[:5] == [(0, 0, 0)] * 5 and f[5] == (47, 140, 255)

def test_status_frame_mode_cue_overrides_battery_leds():
    f = status_frame(battery_pct=10, wifi="off", bt="off", wifi_cue=0.0, bt_cue=0.0,
                     tilt=1.0, mode_cue=("volume", 1.0), now=0.0)
    assert f[:4] == [(255, 204, 0)] * 4

def test_status_frame_low_battery_red():
    f = status_frame(battery_pct=20, wifi="off", bt="off", wifi_cue=0.0, bt_cue=0.0,
                     tilt=1.0, mode_cue=None, now=0.0)
    assert f[0] == (220, 60, 40)

def test_read_status_survives_missing_and_garbage(tmp=None):
    import tempfile, os
    d = tempfile.mkdtemp()
    p = os.path.join(d, "s.json")
    assert read_status(p) == DEFAULT_STATUS
    open(p, "w").write("{half")
    assert read_status(p) == DEFAULT_STATUS
    write_status({"wifi": "connected", "bt": "off", "mode_cue": None}, p)
    assert read_status(p)["wifi"] == "connected"
```

Plus `__main__`-Runner wie in `test_power_button.py`.

- [ ] **Step 2:** `cd Software && python test_led_status.py` → FAIL (`ModuleNotFoundError: led_status`).

- [ ] **Step 3: Implement `led_status.py`.** Hinweise, wo Signatur/Tests etwas offen lassen:
  - `mode_cue` in `status_frame` ist `(mode, level)` oder `None`; bei `level > 0` ersetzt es Index 0–3 mit Farbe × level.
  - WLAN/BT-Pixel: `"off"` → schwarz; sonst Farbe × `max(cue, tilt)` × (`pulse_level(now)` falls `"connecting"`, sonst 1).
  - Akku-Pixel: Farbe × `tilt` für die ersten `battery_leds(pct)`, Rest schwarz; rot wenn `pct <= 25`.
  - `TiltGate`: Hold-Timer läuft nur bei `level >= 1.0`; aktiv → Rückgabe `min(level, (now - t_activated) / FADE_IN_S)`; `level <= 0` → inaktiv.
  - `write_status`: `json.dump` in `path + ".tmp"`, dann `os.replace`. `read_status`: bei `OSError`/`ValueError` → `dict(DEFAULT_STATUS)`.

- [ ] **Step 4:** `python test_led_status.py` → alle OK.

- [ ] **Step 5: Commit** — `git add Software/led_status.py Software/test_led_status.py && git commit -m "Add pure status-LED logic"`

---

### Task 2: `main.py` meldet Zustand + Modus-Signal

**Files:**
- Modify: `Software/main.py` (Modus-Cue bei ~Zeile 470, Main-Loop, `_MODE_CUE_*`-Konstanten bei ~405)
- Modify: `Software/ui_state.py` (neues Feld `self.led_mode_cue = None` in `UIState.__init__`)

**Interfaces:**
- Consumes: `led_status.wireless_status`, `led_status.write_status`.

- [ ] **Step 1:** In `handle_event` den Knopf-Klick (`settings.set("led", "indicator", …)`) ersetzen durch `state.led_mode_cue = {"mode": "volume"|"skip", "ts": time.time()}`; `_MODE_CUE_VOLUME/_SKIP` entfernen.
- [ ] **Step 2:** Im Main-Loop pro Durchlauf das Dict bauen und nur bei Änderung `write_status` aufrufen (letztes Dict in lokaler Variable merken):
  - wifi = `wireless_status(settings.get("connectivity","wifi"), state.wifi_connected, state.wifi_connect_status == "connecting")`
  - bt = `wireless_status(settings.get("connectivity","bluetooth"), state.bt_connected, state.qc_phase == "connecting" or state.bt_pair_status == "pairing" or state.bt_action_status == "working")`
  - `"mode_cue": state.led_mode_cue`
  - `write_status` in `try/except OSError` (nur loggen).
- [ ] **Step 3:** `python test_ui_state.py && python test_power_button.py` → weiterhin grün; `grep -n '"indicator"' Software/*.py` → keine Treffer.
- [ ] **Step 4: Commit** — `git commit -am "main.py publishes LED status via /dev/shm"`

---

### Task 3: LED-Service mit 50-Hz-Schleife

**Files:**
- Modify: `Software/led_control.py` (`NUM_LEDS = 9`, `BUTTON_LEDS = range(6, 9)`; Modi off/static/battery wirken nur noch auf `BUTTON_LEDS`; `flash_indicator` entfernen; neue Methode `set_status(frame: list[tuple])` setzt Index 0–5 (bereits mit `_apply_brightness` skaliert); `refresh()` ruft weiterhin einmal `show()`)
- Modify: `Software/led_service.py` (komplett neue `main()`)

**Interfaces:**
- Consumes: alles aus Task 1; `QMI8658().read_accel_g()`, `MAX17048().read_soc_pct()`.

- [ ] **Step 1: `led_service.main()`** — Schleife mit `LOOP_S = 0.02`:
  - `Settings()` und `read_status()` höchstens alle 0,1 s neu lesen (wie bisher); SOC alle 5 s (bei `OSError` alten Wert behalten).
  - IMU jedes Mal lesen, glätten mit `ema = ema + 0.2 * (accel - ema)` pro Achse; bei `OSError` alten `ema` behalten. Kein IMU (Init-Fehler) → `tilt = 0`.
  - `tilt = gate.update(tilt_level(tilt_deg(ema)), now)`.
  - WLAN/BT-Änderung: beim ersten Lesen nur merken; bei späterer Änderung `cue_start[wifi|bt] = now` → `cue_level(now - cue_start)`.
  - Modus-Cue: neues `ts` → `mode_cue_start = now`; Übergabe `(mode, cue_level(now - mode_cue_start))`.
  - `led.enabled == False` → alles schwarz; sonst `leds.set_status(status_frame(...))` + `leds.refresh()`.
- [ ] **Step 2:** Lokal Syntax prüfen: `python -m py_compile Software/led_service.py Software/led_control.py`.
- [ ] **Step 3: Commit** — `git commit -am "LED service: 50 Hz status animation with tilt gesture"`

---

### Task 4: Auf dem Pi in Betrieb nehmen und kalibrieren

**Files:**
- Modify: `Software/led_status.py` (`UP_VECTOR`, ggf. Winkel/Timings)
- Modify: `CLAUDE.md` (Status-LED-Abschnitt; Boot-Hinweis „Taster nur bis Backlight halten“)

- [ ] **Step 1:** `led_service.py`, `led_control.py`, `led_status.py`, `main.py`, `ui_state.py` per `scp` nach `~/mp3player/`.
- [ ] **Step 2:** Nutzer führt aus: `sudo cp ~/mp3player/led_service.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now led_service.service && sudo systemctl restart mp3player.service`. Prüfen: `systemctl is-active led_service.service` → `active`, Journal ohne Traceback.
- [ ] **Step 3: Kalibrieren:** Nutzer hält Gerät LEDs-oben; per SSH 5× `QMI8658().read_accel_g()` mitschreiben → gemittelt und normiert als `UP_VECTOR`. Deployen, Service neu starten (Nutzer, sudo).
- [ ] **Step 4: Live-Test mit Nutzer:** Hochkippen 1 s → LED 1–6 faden ein; langsam wegdrehen → dimmen flüssig bis aus; WLAN aus/an in den Einstellungen → LED 5 kurz an/aus mit Fade; Knopf-Klick im Playback → LED 1–4 gelb/blau. Winkel/Timings nach Rückmeldung tunen.
- [ ] **Step 5:** CLAUDE.md aktualisieren, Commit.
