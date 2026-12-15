"""Regression tests for shell layout across horizontal and vertical tab modes."""
from types import SimpleNamespace
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ryoser.shell import Prompt, Shell, Tab
from ryoser.term import Screen
from ryoser.web import Document


class _Config:
    def get(self, key):
        return {"margin": 2, "tab_sidebar_width": 24}.get(key)


class OmniboxLayoutTests(unittest.TestCase):
    def make_shell(self, layout="vertical"):
        shell = Shell.__new__(Shell)
        shell.rows, shell.cols = 24, 80
        shell.scr = Screen()
        shell.scr.resize(shell.rows, shell.cols)
        shell.cfg = _Config()
        shell.tab_layout = layout
        shell.focus = False
        shell.prompt = None
        shell._caret = None
        shell.store = SimpleNamespace(is_bookmarked=lambda _url: False)
        doc = Document("https://example.com/articles/reader-layout-regression", "Test page", [], kind="page")
        tab = Tab(1, doc, kind="reader", url=doc.url, title=doc.title)
        shell.tabs, shell.active = [tab], 0
        return shell

    @staticmethod
    def row_text(shell, row):
        return "".join(cell[0] for cell in shell.scr.frame[row])

    def draw(self, shell):
        # This is the same relevant order used by Shell.render().
        shell._draw_omnibox()
        shell._draw_vertical_tabs()

    def test_vertical_omnibox_starts_after_sidebar(self):
        shell = self.make_shell("vertical")
        self.draw(shell)
        text = self.row_text(shell, 1)
        self.assertIn("WORKSPACES / TABS", text[:shell.sidebar_width])
        self.assertTrue(text.find(shell.tab.url) >= shell.page_left + 2, text)
        self.assertNotIn("https://example.com", text[:shell.sidebar_width])

    def test_vertical_go_prompt_is_not_hidden_by_sidebar(self):
        shell = self.make_shell("vertical")
        shell.prompt = Prompt("GO", "https://write.example/path")
        self.draw(shell)
        text = self.row_text(shell, 1)
        self.assertGreaterEqual(text.find("GO ›"), shell.page_left)
        self.assertGreaterEqual(text.find("https://write.example/path"), shell.page_left)
        self.assertIsNotNone(shell._caret)
        self.assertGreaterEqual(shell._caret[1], shell.page_left)

    def test_horizontal_omnibox_keeps_original_position(self):
        shell = self.make_shell("horizontal")
        self.draw(shell)
        text = self.row_text(shell, 1)
        self.assertTrue(text.find(shell.tab.url) >= 3, text)
        self.assertLess(text.find(shell.tab.url), shell.page_left + 2)


if __name__ == "__main__":
    unittest.main()
