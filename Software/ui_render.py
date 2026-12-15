"""Front-display rendering: builds the current screen's view (ui_views) and lets
the active design (themes/, Einstellungen → Anzeige → Design) draw it, then adds
the status-ring and Quick-Connect overlays."""
from PIL import Image, ImageDraw

import themes
import ui_common
import ui_views
from ui_common import W

# UI-Groesse setting (1-5 stepper) -> layout density multiplier. 3 = 100%, matches
# every pixel constant in the designs as tuned. Below 1.0 shrinks fonts/rows/
# margins so more list content fits on screen; above 1.0 grows them for
# readability at the cost of items visible at once.
UI_SCALE_STEPS = {1: 0.75, 2: 0.88, 3: 1.0, 4: 1.15, 5: 1.3}


# Knob-mode icon: (badge, icon, corner radius) per design, radius 44 = circle.
MODE_BADGE = {
    "klassik": ((44, 44, 46), (255, 255, 255), 44),
    "cybercore": ((2, 6, 14), (0, 234, 255), 6),
    "y2k": ((255, 46, 151), (255, 255, 255), 44),
    "glass": ((10, 12, 30), (255, 255, 255), 24),
    "neumorph": ((224, 229, 236), (91, 124, 250), 44),
    "bento": ((28, 28, 30), (198, 244, 50), 20),
    "pixelhaus": ((24, 20, 48), (255, 210, 90), 0),
    "cyberpunk": ((252, 238, 10), (5, 5, 8), 0),
}


def _draw_mode_icon(img, name, opacity, theme_key):
    """Centered badge, drawn once for every design. Supersampled for smooth edges;
    Pixelhaus instead gets a small drawing scaled up to hard pixels."""
    bg, fg, radius = MODE_BADGE.get(theme_key, MODE_BADGE["klassik"])
    size, pixel = 88, theme_key == "pixelhaus"
    n = size // 4 if pixel else size * 3
    badge, mask = Image.new("RGB", (n, n), bg), Image.new("L", (n, n), 0)
    draw = ImageDraw.Draw(badge)
    edge = dict(radius=radius * n / size, outline=fg, width=max(1, n // 44))
    draw.rounded_rectangle([0, 0, n - 1, n - 1], **edge)
    ui_common.icon(draw, name, (n - 1) / 2, (n - 1) / 2, n * 0.5, fg)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, n - 1, n - 1], radius=edge["radius"], fill=round(255 * opacity))
    how = Image.NEAREST if pixel else Image.LANCZOS
    at = (W - size) // 2
    img.paste(badge.resize((size, size), how), (at, at), mask.resize((size, size), how))


def _theme(state):
    return themes.get(state.settings.get("display", "theme"))


def _ctx(state):
    return ui_views.RenderCtx(UI_SCALE_STEPS[state.settings.get("display", "ui_scale")], ui_views.status(state))


def render(state):
    theme, ctx = _theme(state), _ctx(state)
    view = ui_views.build(state)
    img = getattr(theme, "draw_" + view.KIND)(view, ctx)
    if state.status_ring_visible():
        theme.draw_status(img, ctx.status, ctx)
    icon = ui_views.mode_icon(state)
    if icon:
        _draw_mode_icon(img, *icon, state.settings.get("display", "theme"))
    if state.qc_active:
        qc = ui_views.quick_connect(state)
        if qc is not None:
            theme.draw_quick_connect(img, qc, ctx)
    return img


def animating(state):
    """True while the active design is mid-animation and wants frames even
    without input - the Pixelhaus camera flight (see main.py), or while the
    knob-mode icon is showing (smooth fade)."""
    return ui_views.mode_icon(state) is not None or getattr(_theme(state), "animating", lambda: False)()


def render_shutdown(state=None):
    """Standalone message screen for the power-button long-press (power_button.py) -
    not part of the screen/state machine (nothing to navigate back from)."""
    if state is None:
        return themes.klassik.draw_shutdown(None)
    return _theme(state).draw_shutdown(_ctx(state))
