"""Übergabe eines Bildes an Googles SynthID Detector.

Das unsichtbare SynthID-Wasserzeichen lässt sich nicht lokal lesen. Der Scanner legt
das Bild deshalb nur lokal ab und öffnet Googles Portal. Hochgeladen wird nichts
automatisch - das entscheidet der Anwender.
"""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from c2pa_scanner.infrastructure.c2pa_reader import sniff_mime

SYNTHID_DETECTOR_URL = "https://synthid.com/"

_FALLBACK_STEM = "bild"
_MAX_STEM_LENGTH = 80
_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "image/jpeg": (".jpg", ".jpeg"),
    "image/png": (".png",),
    "image/webp": (".webp",),
    "image/avif": (".avif",),
    "image/heic": (".heic", ".heif"),
    "image/gif": (".gif",),
    "image/tiff": (".tif", ".tiff"),
    "image/bmp": (".bmp",),
}


def _image_mime(data: bytes) -> str:
    # GIF und BMP kennt die C2PA-Erkennung nicht, als Bild speichern lassen sie sich trotzdem.
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"BM"):
        return "image/bmp"
    return sniff_mime(data, "")


def is_image(data: bytes) -> bool:
    """Prüft am Inhalt, ob wirklich ein Bild vorliegt und keine Fehlerseite."""
    return _image_mime(data).startswith("image/")


def suggested_filename(image_url: str, data: bytes) -> str:
    """Schlägt einen Dateinamen vor, dessen Endung zum tatsächlichen Inhalt passt.

    CMS liefern Bilder oft unter einer Adresse ohne oder mit falscher Endung aus.
    """
    name = unquote(urlsplit(image_url).path).rstrip("/").rsplit("/", 1)[-1]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]', "_", name).strip(" .")
    stem, _, suffix = name.rpartition(".")
    extension = f".{suffix.lower()}"
    if not any(extension in options for options in _EXTENSIONS.values()):
        # Kein Bildsuffix: "v1.2" und "4711" gehoeren ganz zum Namen.
        stem, extension = name, ""
    allowed = _EXTENSIONS.get(_image_mime(data), ())
    if allowed and extension not in allowed:
        extension = allowed[0]
    return f"{stem[:_MAX_STEM_LENGTH] or _FALLBACK_STEM}{extension}"
