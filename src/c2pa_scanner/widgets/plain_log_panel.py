"""Log-Panel, das Nachrichten woertlich anzeigt statt sie als Markup auszuwerten."""

from __future__ import annotations

from datetime import datetime

from textual_widgets import LogPanel

from c2pa_scanner.text_safety import clean, plain_text

_LEVEL_STYLE = {"success": "green", "warning": "yellow", "error": "bold red", "debug": "dim"}


class PlainLogPanel(LogPanel):  # type: ignore[misc]
    """Die Meldungen enthalten fremde Adressen und Fehlertexte, aber nie eigenes Markup."""

    def write_log(self, text: str, level: str = "info") -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")  # noqa: DTZ005 - lokale Zeit
        self._lines.append(f"{timestamp} {clean(text)}")
        message = plain_text(text)
        message.stylize(_LEVEL_STYLE.get(level, ""))
        line = plain_text(f"{timestamp} ")
        line.stylize("dim")
        line.append_text(message)
        self.write(self.highlighter(line))
