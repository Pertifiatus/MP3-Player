# Status-LEDs (Akku, WLAN, BT, Knopf-Modus) mit Kipp-Geste

## Warum
6 neue LEDs auf dem Board sollen den Gerätezustand zeigen, ohne das Display zu wecken: per Kipp-Geste (LEDs nach oben) und kurz bei relevanten Änderungen. Im Normalzustand sind sie aus (Akku, nachts nicht störend).

## Verhalten (vom Nutzer festgelegt)
- **LED 1–4 = Akku**, 25-%-Schritte. Leuchten **nur** beim Hochkippen und für die Knopf-Modus-Anzeige.
- **LED 5 = WLAN, LED 6 = Bluetooth:** aus = Funk aus · pulsierend = verbindet/koppelt · dauerhaft an = verbunden.
  Bei Zustandsänderung: schneller Fade-in, 2 s halten, langsamer Fade-out.
- **Kipp-Geste:** Gerät so gedreht, dass die LEDs nach oben zeigen, 1 s gehalten → LED 1–6 faden schnell ein. Beim Wegdrehen werden sie mit zunehmendem Winkel **flüssig** dunkler.
- **Playback:** Knopf-Klick schaltet wie bisher Titel-Sprung ↔ Lautstärke; der neue Modus wird auf **LED 1–4** angezeigt (ersetzt den deaktivierten Einzel-LED-Blitz).
- Die 3 Tasten-LEDs (Play/Pause, Shuffle, Stop) bleiben wie bisher über Einstellungen → LED gesteuert.

## Ansätze
1. **LED-Service liest den IMU selbst (~50 Hz), `main.py` meldet nur Statusänderungen über eine RAM-Datei.** ← gewählt: am flüssigsten, wenigste neue Teile.
2. `main.py` liest IMU und schickt Neigung per Socket: mehr Code, Flüssigkeit hängt am ~70-ms-Render-Loop.
3. LEDs direkt aus `main.py`: scheidet aus, `rpi_ws281x` braucht root.

## Umsetzung
- **Statuskanal:** `main.py` schreibt bei Änderung `/dev/shm/mp3player_leds.json` (atomar: tmp + rename):
  `{"wifi": "off|connecting|connected", "bt": "off|connecting|connected", "mode_cue": {"mode": "skip|volume", "ts": …}}`.
  Der bisherige `settings["led"]["indicator"]`-Eintrag entfällt. `settings.json` bleibt reine Einstellungsdatei (keine SD-Schreiblast).
- **`led_service.py`:** Schleife auf ~50 Hz, nicht-blockierende Animation (ersetzt das blockierende `flash_indicator`). Liest Statusdatei, `settings.json` (Helligkeit/an-aus) und alle ~5 s den MAX17048.
- **Neigung:** Beschleunigung mit gleitendem Mittel glätten; φ = 90° − Winkel zwischen Messvektor und kalibriertem „LEDs-oben“-Vektor.
- **Reine Logik** (Hüllkurven, Winkel→Helligkeit, Akku→LED-Anzahl) als Funktionen in `led_control.py`, mit kleinem `test_led_control.py` (ohne Hardware).

## Meine Entscheidungen (bitte prüfen)
- **Kippwinkel** (vom Nutzer, wird am Gerät feingetunt): Kippwinkel φ = 0° liegend, 90° auf der Seite mit LEDs nach oben. **60°–90° = „oben“** (1 s halten zum Auslösen). Beim Wegdrehen linear dunkler bis 0 bei 20° (meine Annahme). Bei 0 erlischt die Anzeige; erneutes Auslösen braucht wieder 1 s. Alle Winkel als Konstanten oben in `led_control.py`.
- **Timings:** Fade-in 0,15 s · Halten 2 s · Fade-out 1,0 s · Pulsperiode 1,5 s.
- **Farben:** WLAN türkis (51,225,176), BT blau (47,140,255). Akku grün, bei ≤ 25 % rot. Modus-Anzeige: Lautstärke gelb, Titel-Sprung blau, mit derselben Hüllkurve (schnell ein, 2 s, langsam aus).
- **Akku-Stufen:** LED n leuchtet, wenn SOC > (n−1)·25 %; also 1 % → 1 LED, 76 % → 4 LEDs.
- **WLAN an, aber nicht verbunden** = LED aus (nur die drei vorgegebenen Zustände).
- **Globale LED-Einstellungen gelten auch hier:** Helligkeit (1–5) skaliert alles; „LED aus“ (auch durch kurzen Power-Taster-Druck) schaltet auch die Statusanzeige aus.
- `led_service` und `main.py` lesen den IMU beide; I2C-Blocklesungen sind einzelne Transaktionen, das ist unkritisch.

## Vor dem Bauen am Gerät zu ermitteln
- ~~Ketten-Reihenfolge~~ geklärt: LED 1–6 = Index 0–5, Tasten-LEDs = Index 6–8 (`NUM_LEDS` = 9).
- **„LEDs oben“-Vektor:** Gerät in die Position halten, `read_accel_g()` mitschreiben → Konstante.

## Nicht-Ziele
- Keine neuen Einstellungsmenüs (Farben/Winkel sind Konstanten im Code).
- Kein Interrupt-Betrieb des IMU (Polling reicht).
