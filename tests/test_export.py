"""Tests fuer den Findings-Export (JSON / JIRA-Markdown / JIRA-Wiki / Text)."""

from __future__ import annotations

import re

import pytest

from c2pa_scanner.domain.models import ImageFinding, Verdict
from c2pa_scanner.services.export import build_jira, build_text


def _finding(**kwargs: object) -> ImageFinding:
    base: dict[str, object] = {
        "image_url": "https://example.com/img.jpg",
        "page_url": "https://example.com/seite",
        "has_c2pa": True,
        "digital_source_type": "trainedAlgorithmicMedia",
        "verdict": Verdict.AI_GENERATED,
        "width": 1200,
        "height": 800,
    }
    base.update(kwargs)
    return ImageFinding(**base)  # type: ignore[arg-type]


def test_markdown_is_default_with_separator_row() -> None:
    out = build_jira([_finding()]).splitlines()
    assert out[0] == "| Status | Herkunft | Bild | Größe | Seite |"
    assert out[1] == "| --- | --- | --- | --- | --- |"
    assert out[2].startswith("| KI-generiert | trainedAlgorithmicMedia |")
    assert out[2].endswith("| 1200x800 | https://example.com/seite |")


def test_markdown_escapes_pipe_and_newline_in_cells() -> None:
    finding = _finding(
        verdict=Verdict.ERROR,
        error="Timeout | Zeile1\nZeile2",
        digital_source_type=None,
    )
    row = build_jira([finding]).splitlines()[2]
    assert "Timeout \\| Zeile1<br>Zeile2" in row
    # keine rohen Zeilenumbrueche, die die Tabelle brechen wuerden
    assert "\n" not in row


def test_wiki_format_uses_double_pipe_header() -> None:
    out = build_jira([_finding()], fmt="wiki").splitlines()
    assert out[0] == "||Status||Herkunft||Bild||Größe||Seite||"
    assert out[1].startswith("|KI-generiert|trainedAlgorithmicMedia|")


def test_fmt_is_case_insensitive() -> None:
    assert build_jira([_finding()], fmt="WIKI").startswith("||Status||")
    assert build_jira([_finding()], fmt="Markdown").startswith("| Status |")


def _row(finding: ImageFinding, fmt: str) -> str:
    return build_jira([finding], fmt=fmt).splitlines()[-1]


def test_wiki_neutralizes_foreign_markup() -> None:
    finding = _finding(
        digital_source_type=None,
        generator="a|b\n|c [x|http://evil.example] !http://evil.example/i.png! {html} c:\\\\d",
        image_url="https://example.com/a|b!c[1] d.jpg",
    )
    row = _row(finding, "wiki")
    assert re.search(r"(?<!\\)[\[\]{}!]", row) is None
    assert len(re.findall(r"(?<!\\)\|", row)) == 6
    assert "\\\\" not in row
    assert "https://example.com/a%7Cb%21c%5B1%5D%20d.jpg" in row


def test_markdown_neutralizes_foreign_markup() -> None:
    finding = _finding(
        digital_source_type=None,
        generator="![x](http://evil.example/i.png) <img src=x> `y`",
        image_url="https://example.com/a](b).jpg",
    )
    row = _row(finding, "markdown")
    assert re.search(r"(?<!\\)[\[\]!<>`]", row) is None
    assert "https://example.com/a%5D(b).jpg" in row


@pytest.mark.parametrize("start", ["=", "+", "-", "@", " =", '"='])
def test_text_export_has_no_formulas(start: str) -> None:
    finding = _finding(digital_source_type=None, generator=f"{start}1+1\tx\r\ny\x1b")
    lines = build_text([finding]).splitlines()
    assert len(lines) == 2
    cells = lines[1].split("\t")
    assert len(cells) == 5
    assert cells[1] == f"'{start}1+1 x y"
