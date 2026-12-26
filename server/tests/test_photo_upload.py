"""Photo upload → Pillow/pillow-heif decode → OCR request.

Only the LLM and the translation step are faked, so a Pillow or
pillow-heif update that breaks decoding fails here before it deploys.
"""

from io import BytesIO

import pytest
from PIL import Image

import processing.llm as llm
from processing.images import encode_for_ocr

_RECIPE = {
    "title": "Zopf",
    "ingredients": ["500 g Zopfmehl", "3 dl Milch"],
    "steps": ["Alles verkneten.", "Backen."],
    "source_name": "Tiptopf",
}


def _photo(fmt, size=(2400, 1200), mode="RGB", **save):
    """Left half red, right half blue."""
    img = Image.new("RGB", size, (220, 20, 20))
    img.paste((20, 20, 220), (size[0] // 2, 0, size[0], size[1]))
    out = BytesIO()
    img.convert(mode).save(out, format=fmt, **save)
    return out.getvalue()


def _is_red(pixel):
    return pixel[0] > 150 and pixel[2] < 100


@pytest.mark.parametrize("fmt, mode, name", [
    ("JPEG", "RGB", "zopf.jpg"),
    ("PNG", "RGBA", "zopf.png"),
    ("WEBP", "RGB", "zopf.webp"),
    ("HEIF", "RGB", "zopf.heic"),
])
def test_uploaded_photo_reaches_the_llm_as_jpeg(client, test_db, monkeypatch, fmt, mode, name):
    sent = []

    async def complete_json(**kwargs):
        if kwargs.get("image_jpeg"):
            sent.append(kwargs["image_jpeg"])
            return dict(_RECIPE)
        raise llm.LLMError("only OCR is faked")

    monkeypatch.setattr(llm, "is_enabled", lambda: True)
    monkeypatch.setattr(llm, "complete_json", complete_json)

    r = client.post("/app/add/file", files={"file": (name, _photo(fmt, mode=mode))})

    assert r.status_code < 400
    assert "/app/recipes/" in r.headers.get("HX-Redirect", "")
    img = Image.open(BytesIO(sent[0]))
    assert (img.format, img.size) == ("JPEG", (1600, 800))
    assert _is_red(img.getpixel((200, 400)))
    assert not _is_red(img.getpixel((1400, 400)))


def test_exif_orientation_is_applied_and_metadata_dropped():
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90° clockwise to display
    exif[0x010F] = "SecretCam"
    img = Image.open(BytesIO(encode_for_ocr(_photo("JPEG", (800, 400), exif=exif))))
    assert img.size == (400, 800)
    assert _is_red(img.getpixel((200, 100)))
    assert not img.getexif()
