from __future__ import annotations

import json
import os
import re
import shutil
import sys
import unicodedata
from dataclasses import dataclass
from enum import Enum, auto
from typing import Final, TextIO

# Legacy: hax before 0.8.0 cuts tool output lines at 500 bytes. Remove the line splitting once that
# version is the oldest supported.
AGENT_LINE_BYTES: Final = 480


class Role(Enum):
    NAME = auto()
    HEADING = auto()
    TYPE = auto()
    QUIET = auto()
    OK = auto()
    WARN = auto()
    ERROR = auto()


ROLE_SGR: Final = {
    Role.NAME: "1",
    Role.HEADING: "1",
    Role.TYPE: "36",
    Role.QUIET: "2",
    Role.OK: "32",
    Role.WARN: "33",
    Role.ERROR: "31",
}
SGR: Final = re.compile(
    "(" + "|".join(re.escape(f"\x1b[{code}m") for code in {*ROLE_SGR.values(), "0"}) + ")"
)


@dataclass(frozen=True)
class Style:
    color: bool

    def __call__(self, text: str, role: Role) -> str:
        """`text` in the role's color; styled text resets all attributes, so it cannot nest."""
        return f"\x1b[{ROLE_SGR[role]}m{text}\x1b[0m" if self.color and text else text


PLAIN: Final = Style(color=False)


def read_by_person(stream: TextIO) -> bool:
    # A dumb terminal shows no escapes, and agents that run commands in a terminal often use one.
    return stream.isatty() and os.environ.get("TERM") != "dumb"


def terminal_style(stream: TextIO) -> Style:
    return Style(read_by_person(stream) and not os.environ.get("NO_COLOR"))


def terminal_columns() -> int | None:
    """The width of the terminal on which a person reads stdout, or None for other readers."""
    if not read_by_person(sys.stdout):
        return None
    # Before Python 3.11, a terminal without a configured size reports 0 columns.
    return shutil.get_terminal_size().columns or 80


def display_width(text: str) -> int:
    """Terminal columns `text` takes, counting wide characters twice and marks drawn on another
    character not at all; other zero-width characters and emoji sequences make this an estimate."""
    return sum(
        0
        if unicodedata.category(char) in ("Mn", "Me")
        else 2
        if unicodedata.east_asian_width(char) in "WF"
        else 1
        for char in text
    )


def clip(text: str, columns: int) -> str:
    """`text` cut to fit in `columns`, ending with "…" when cut."""
    if display_width(text) <= columns:
        return text
    if columns < 1:
        return ""
    room = columns - display_width("…")
    end = 0
    while display_width(text[: end + 1]) <= room:
        end += 1
    return text[:end].rstrip() + "…"


def sanitize_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(
        char
        for char in value
        if char in "\n\t"
        or (ord(char) >= 32 and not 127 <= ord(char) <= 159 and not 0xD800 <= ord(char) <= 0xDFFF)
    )


def sanitize_styled(text: str) -> str:
    """`text` sanitized except for the SGR sequences `Style` writes, so that untrusted text that
    reaches output unsanitized can at most take on a role's color."""
    parts = SGR.split(text)
    return "".join(part if index % 2 else sanitize_text(part) for index, part in enumerate(parts))


def one_line(value: object) -> str:
    return " ".join(sanitize_text(value).split())


def dump_json(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False, indent=2)
    # JSON leaves DEL and C1 controls raw, and terminals may act on them.
    return re.sub("[\x7f-\x9f]", lambda match: f"\\u{ord(match.group()):04x}", text)


def split_long_line(line: str, max_bytes: int) -> list[str]:
    chunks = []
    while len(line.encode()) > max_bytes:
        bytes_used = 0
        cut = 0
        for index, char in enumerate(line):
            char_bytes = len(char.encode())
            if bytes_used + char_bytes > max_bytes:
                break
            bytes_used += char_bytes
            cut = index + 1

        whitespace = max(line.rfind(" ", 0, cut), line.rfind("\t", 0, cut))
        if whitespace > 0 and len(line[:whitespace].encode()) >= max_bytes // 2:
            chunks.append(line[:whitespace])
            line = line[whitespace + 1 :]
        else:
            chunks.append(line[:cut])
            line = line[cut:]
    chunks.append(line)
    return chunks


def write_output(value: str, raw: bool = False, style: Style = PLAIN) -> None:
    """Write text for reading, or `raw` JSON for parsers, which must reach them unaltered. Text in
    a coloring `style` keeps its SGR sequences."""
    if not raw:
        value = sanitize_styled(value) if style.color else sanitize_text(value)
        # Terminal output does not reach hax, and a split could cut its color sequences.
        if os.environ.get("AI_AGENT") == "hax" and not read_by_person(sys.stdout):
            parts = (split_long_line(line, AGENT_LINE_BYTES) for line in value.splitlines())
            value = "\n".join(part for line_parts in parts for part in line_parts)
    sys.stdout.write(value if value.endswith("\n") else value + "\n")


def write_diagnostic(message: str, role: Role) -> None:
    """Write `message` to stderr after the program's name, colored by `role` on terminals."""
    prefix = terminal_style(sys.stderr)("hax-mcp:", role)
    print(f"{prefix} {message}", file=sys.stderr)
