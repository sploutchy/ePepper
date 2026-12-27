"""Panel row 82 doesn't draw properly on our device, so the section labels
under a one-line title must not have any ink there."""

import pytest

from config import DISPLAY_WIDTH
from rendering.layout import render_recipe

BAD_ROW = 82


@pytest.mark.parametrize("lang", ["de", "fr", "it", "en"])
def test_section_labels_avoid_the_bad_row(lang):
    img, _ = render_recipe({
        "title": "Gratin",
        "total_time": 30,
        "servings": "4",
        "ingredients": ["1 kg Kartoffeln"],
        "instructions": [{"type": "step", "text": "Backen."}],
        "lang": lang,
    }, source="Migros")
    inked = [x for x in range(DISPLAY_WIDTH) if img.getpixel((x, BAD_ROW)) == 0]
    # Only the 1 px vertical column divider may cross it.
    assert len(inked) == 1
