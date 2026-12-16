from __future__ import annotations

import io
import os
import unittest
from unittest import mock

from support import TerminalOutput

from hax_mcp import text


class TextTests(unittest.TestCase):
    def test_terminal_controls_are_escaped_in_json(self) -> None:
        self.assertEqual(text.dump_json("a\x1b\x9bb"), '"a\\u001b\\u009bb"')

    def test_hax_output_splits_long_lines_except_raw(self) -> None:
        value = "word " * 300
        for raw, split in ((False, True), (True, False)):
            stdout = io.StringIO()
            with mock.patch.dict(os.environ, {"AI_AGENT": "hax"}), mock.patch("sys.stdout", stdout):
                text.write_output(value, raw)
            lines = stdout.getvalue().splitlines()
            self.assertEqual(all(len(x) <= text.AGENT_LINE_BYTES for x in lines), split)

    def test_hax_output_on_a_terminal_keeps_lines_whole(self) -> None:
        value = "\x1b[1m" + "word " * 300 + "\x1b[0m"
        for style in (text.Style(color=True), text.PLAIN):
            stdout = TerminalOutput()
            with mock.patch.dict(os.environ, {"AI_AGENT": "hax", "TERM": "xterm"}, clear=True):
                with mock.patch("sys.stdout", stdout):
                    text.write_output(value, style=style)
            lines = stdout.getvalue().splitlines()
            self.assertEqual(len(lines), 1, style)

    def test_output_strips_terminal_controls(self) -> None:
        stdout = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("sys.stdout", stdout):
            text.write_output("a\x1b[2Jb")
        self.assertEqual(stdout.getvalue(), "a[2Jb\n")

    def test_styled_output_keeps_only_color_sequences(self) -> None:
        stdout = io.StringIO()
        with mock.patch("sys.stdout", stdout):
            text.write_output("\x1b[1ma\x1b[0m\x1b[2Jb\x1b[8mc", style=text.Style(color=True))
        self.assertEqual(stdout.getvalue(), "\x1b[1ma\x1b[0m[2Jb[8mc\n")

    def test_display_width_counts_terminal_columns(self) -> None:
        self.assertEqual(text.display_width("a界e\u0301"), 4)
        self.assertEqual(text.display_width("\u0926\u0947\u0916"), 2)
        self.assertEqual(text.clip("a界bc", 3), "a…")
        self.assertEqual(text.clip("ab cd", 4), "ab…")
        self.assertEqual(text.clip("abc", 3), "abc")

    def test_unsized_terminal_has_the_default_width(self) -> None:
        stdout = mock.Mock(isatty=lambda: True)
        unsized = os.terminal_size((0, 0))
        with mock.patch("sys.stdout", stdout), mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("shutil.get_terminal_size", return_value=unsized):
                self.assertEqual(text.terminal_columns(), 80)

    def test_dumb_terminal_gets_the_layout_for_other_readers(self) -> None:
        stdout = mock.Mock(isatty=lambda: True)
        with mock.patch("sys.stdout", stdout), mock.patch.dict(os.environ, {"TERM": "dumb"}):
            self.assertIsNone(text.terminal_columns())

    def test_color_needs_a_terminal_without_opt_outs(self) -> None:
        cases = [
            ({}, True, True),
            ({}, False, False),
            ({"NO_COLOR": "1"}, True, False),
            ({"NO_COLOR": ""}, True, True),
            ({"TERM": "dumb"}, True, False),
            ({"AI_AGENT": "hax"}, True, True),
        ]
        for environment, tty, color in cases:
            stream = mock.Mock(isatty=lambda tty=tty: tty)
            with mock.patch.dict(os.environ, environment, clear=True):
                self.assertEqual(text.terminal_style(stream).color, color, environment)


if __name__ == "__main__":
    unittest.main()
