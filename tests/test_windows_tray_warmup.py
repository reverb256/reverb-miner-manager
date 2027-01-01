"""Hygiene checks for the Windows manager's /tray first render.

The app starts hidden with /tray. Hiding the window before WPF completes a
layout and render pass left the visual tree unrealized, so the first tray
restore showed a blank white client area while the dashboard was built.
"""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN_WINDOW = ROOT / "windows" / "ReverbMinerManager" / "Views" / "MainWindow.xaml.cs"


class TrayWarmUp(unittest.TestCase):
    def setUp(self):
        self.source = MAIN_WINDOW.read_text(encoding="utf-8")
        start = self.source.index("if (app.StartMinimizedToTray)")
        self.block = self.source[start:start + 1800]
        method_start = self.source.index("private void FinishTrayWarmUp()")
        self.finish = self.source[method_start:method_start + 500]

    def test_tray_start_renders_before_hiding(self):
        self.assertIn("ShowInTaskbar = false", self.block)
        self.assertIn("ContentRendered += (s, e) => FinishTrayWarmUp();", self.block)
        self.assertIn("MinimizeToTray();", self.finish)

    def test_tray_start_parks_offscreen_and_restores_center(self):
        self.assertIn("Left = area.Left - Width - 100;", self.block)
        self.assertIn("Top = area.Top - Height - 100;", self.block)
        self.assertIn("_centeredLeft = area.Left", self.block)
        self.assertIn("Left = _centeredLeft;", self.finish)
        self.assertIn("Top = _centeredTop;", self.finish)
        self.assertIn("ShowInTaskbar = true;", self.finish)

    def test_no_hide_before_render(self):
        self.assertNotIn("Dispatcher.BeginInvoke", self.block)
        self.assertIn("fallback", self.block)


if __name__ == "__main__":
    unittest.main()
