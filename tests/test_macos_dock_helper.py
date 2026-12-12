#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for macOS Flet Dock icon helper."""

import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from utils.macos_dock_helper import prepare_macos_flet_dock_icon


class TestMacOSDockHelper(unittest.TestCase):
    def setUp(self):
        self._orig_flet_view_path = os.environ.get("FLET_VIEW_PATH")
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.repo_root = str(Path(__file__).resolve().parent.parent)

    def tearDown(self):
        if self._orig_flet_view_path is None:
            os.environ.pop("FLET_VIEW_PATH", None)
        else:
            os.environ["FLET_VIEW_PATH"] = self._orig_flet_view_path
        self.tmp_dir.cleanup()

    def test_1_windows_noop(self):
        os.environ.pop("FLET_VIEW_PATH", None)
        with patch("utils.macos_dock_helper.sys.platform", "win32"):
            res = prepare_macos_flet_dock_icon(
                base_dir=self.repo_root,
                cache_root=Path(self.tmp_dir.name),
            )
        self.assertIsNone(res)
        self.assertNotIn("FLET_VIEW_PATH", os.environ)

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_2_macos_creates_signed_custom_viewer_and_caches(self):
        cache_root = Path(self.tmp_dir.name) / "flet_view_cache"
        os.environ.pop("FLET_VIEW_PATH", None)

        res1 = prepare_macos_flet_dock_icon(
            base_dir=self.repo_root,
            cache_root=cache_root,
        )
        self.assertIsNotNone(res1)
        self.assertEqual(os.environ.get("FLET_VIEW_PATH"), res1)

        viewer_app = Path(res1) / "BlogAutomation.app"
        self.assertTrue(viewer_app.is_dir())

        icns_file = viewer_app / "Contents" / "Resources" / "AppIcon.icns"
        self.assertTrue(icns_file.is_file())
        self.assertGreater(icns_file.stat().st_size, 10 * 1024)

        assets_car = viewer_app / "Contents" / "Resources" / "Assets.car"
        self.assertFalse(assets_car.exists())

        with open(viewer_app / "Contents" / "Info.plist", "rb") as fp:
            pl = plistlib.load(fp)
        self.assertNotIn("CFBundleIconName", pl)
        self.assertEqual(pl.get("CFBundleIconFile"), "AppIcon.icns")
        self.assertEqual(pl.get("CFBundleDisplayName"), "블로그자동화")
        self.assertEqual(pl.get("CFBundleName"), "블로그자동화")
        self.assertEqual(pl.get("CFBundleIdentifier"), "com.lionhapkido.blogautomation.viewer")

        verify = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(viewer_app)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(verify.returncode, 0, msg=verify.stdout)

        # Second call hits cache without invoking codesign
        with patch("utils.macos_dock_helper.subprocess.run") as mock_run:
            res2 = prepare_macos_flet_dock_icon(
                base_dir=self.repo_root,
                cache_root=cache_root,
            )
        mock_run.assert_not_called()
        self.assertEqual(res2, res1)
        self.assertEqual(os.environ.get("FLET_VIEW_PATH"), res1)


if __name__ == "__main__":
    unittest.main()
