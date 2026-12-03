"""Small, theme-colored monogram badges embedded in themed PDF exports (Export PDF "with my
theme", on both the project status and portfolio reports). xhtml2pdf's own inline-SVG support is
unreliable for anything beyond the very simplest shapes (the same reason renderer.py picked
xhtml2pdf over weasyprint in the first place -- no system libraries, but weaker rendering fidelity
in exchange), so rather than gambling on the same multi-path mascot SVGs base.html uses rendering
correctly inside a PDF, each theme gets one small circle-plus-monogram badge drawn once with
Pillow (already an installed dependency here -- no new package added) and cached as a base64 PNG
data URI, embeddable directly via a plain <img src="..."> tag that every HTML-to-PDF renderer
handles reliably.
"""

from __future__ import annotations

import base64
from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from pmo_agents.gamification.levels import THEME_DISPLAY

THEME_MONOGRAMS: dict[str, str] = {
    "robot": "R", "action_figure": "AF", "arcade": "AR", "superhero": "S",
    "fantasy": "W", "pop_star": "PS", "philosopher": "PH",
}
_SIZE = 64


@lru_cache(maxsize=None)
def theme_icon_data_uri(theme: str) -> str:
    """Returns a `data:image/png;base64,...` string for the given theme, falling back to the
    robot badge for an unrecognized value -- cached since there are only 7 possible inputs and
    redrawing one on every export request would be pure waste."""
    display = THEME_DISPLAY.get(theme, THEME_DISPLAY["robot"])
    monogram = THEME_MONOGRAMS.get(theme, "R")

    image = Image.new("RGBA", (_SIZE, _SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((0, 0, _SIZE - 1, _SIZE - 1), fill=display["color"])

    font = ImageFont.load_default(size=24 if len(monogram) == 1 else 18)
    bbox = draw.textbbox((0, 0), monogram, font=font)
    text_w, text_h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(
        ((_SIZE - text_w) / 2 - bbox[0], (_SIZE - text_h) / 2 - bbox[1]),
        monogram, fill="#ffffff", font=font,
    )

    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
