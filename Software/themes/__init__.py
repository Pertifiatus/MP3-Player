"""Front-display designs (Einstellungen → Anzeige → Design), one module each - see
docs/superpowers/specs/2026-10-12-design-themes-design.md. Every module draws
the views from ui_views with its own layout; ui_render picks the active one.

Adding a design: new module here + entry in THEMES + its choice in
ui_state.THEME_CHOICES (test_ui_render checks both lists match)."""
from themes import bento, klassik, pixelhaus

THEMES = {
    "klassik": klassik,
    "bento": bento,
    "pixelhaus": pixelhaus,
}


def get(name):
    """Klassik for unknown names too: settings.json may still hold a removed design."""
    return THEMES.get(name, klassik)
