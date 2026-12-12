# -*- coding: utf-8 -*-
import io
import json
import os
import tempfile
import threading
import time
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from blog_writer_app import BlogWriterApp
from modules.mobile_portal_client import DEFAULT_MONTHLY_PHOTO_LIMIT, MobilePortalClient
from modules.settings_backup_manager import (
    SettingsBackupManager,
    decrypt_for_serial,
    encrypt_for_serial,
)
from utils.security_utils import deobfuscate_dict_fields, obfuscate_dict_fields


class TestStage3OneClickBackupQuota(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.pc_a_cfg = os.path.join(self.tmp_dir.name, "pc_a", "config")
        self.pc_a_data = os.path.join(self.tmp_dir.name, "pc_a", "data")
        self.pc_b_cfg = os.path.join(self.tmp_dir.name, "pc_b", "config")
        self.pc_b_data = os.path.join(self.tmp_dir.name, "pc_b", "data")
        os.makedirs(self.pc_a_cfg, exist_ok=True)
        os.makedirs(self.pc_a_data, exist_ok=True)
        os.makedirs(self.pc_b_cfg, exist_ok=True)
        os.makedirs(self.pc_b_data, exist_ok=True)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_1_monthly_photo_quota_tracking_and_month_reset(self):
        portal_cfg = os.path.join(self.pc_a_cfg, "portal_config.json")
        client = MobilePortalClient(app=None, config_path=portal_cfg)
        q0 = client.get_monthly_photo_quota()
        self.assertEqual(q0["limit"], DEFAULT_MONTHLY_PHOTO_LIMIT)
        self.assertEqual(q0["used"], 0)
        self.assertEqual(q0["remaining"], DEFAULT_MONTHLY_PHOTO_LIMIT)

        q1 = client.record_downloaded_photos(35, 7 * 1024 * 1024)
        self.assertEqual(q1["used"], 35)
        self.assertEqual(q1["remaining"], DEFAULT_MONTHLY_PHOTO_LIMIT - 35)
        self.assertEqual(q1["mb_used"], 7.0)

        new_limit = client.update_monthly_photo_limit(500)
        self.assertEqual(new_limit, 500)
        self.assertEqual(client.get_monthly_photo_quota()["remaining"], 465)

        # Simulate month rollover -> automatic reset to 0
        with open(client.quota_path, "r", encoding="utf-8") as f:
            raw_q = json.load(f)
        raw_q["month"] = "2020-01"
        raw_q["photos_used"] = 499
        with open(client.quota_path, "w", encoding="utf-8") as f:
            json.dump(raw_q, f)

        q_reset = client.get_monthly_photo_quota()
        self.assertEqual(q_reset["used"], 0)
        self.assertEqual(q_reset["remaining"], 500)

    def test_2_cross_pc_zip_backup_reencrypts_obf_and_blocks_zip_slip(self):
        # Populate PC-A config with encrypted OBF fields + sensitive machine-specific files
        with patch("utils.security_utils.get_machine_id", return_value="MACHINE-AAA-111"):
            ai_obf = obfuscate_dict_fields(
                {"gemini_api_key": "AIza-SECRET-GEMINI-KEY", "model": "gemini-2.5"},
                ["gemini_api_key"],
            )
            user_obf = obfuscate_dict_fields(
                {
                    "dojang_name": "라이온 합기도",
                    "naver_client_secret": "NAVER-SEC-999",
                    "blog_manual_folder": "C:\\Users\\OldWinPC\\수동이미지",
                },
                ["naver_client_secret"],
            )
        with open(os.path.join(self.pc_a_cfg, "ai_settings.txt"), "w", encoding="utf-8") as f:
            json.dump(ai_obf, f, ensure_ascii=False)
        with open(os.path.join(self.pc_a_cfg, "user_settings.txt"), "w", encoding="utf-8") as f:
            json.dump(user_obf, f, ensure_ascii=False)
        with open(os.path.join(self.pc_a_cfg, "rules_blog.txt"), "w", encoding="utf-8") as f:
            f.write("CUSTOM BLOG RULE")
        os.makedirs(os.path.join(self.pc_a_cfg, "training_planner"), exist_ok=True)
        with open(os.path.join(self.pc_a_cfg, "training_planner", "curriculum.md"), "w", encoding="utf-8") as f:
            f.write("# Curriculum")
        # Machine-only files that MUST be excluded from ZIP
        for excluded in (".machine_id", "naver_cookies.json", "serial_config.json", "device_info.json"):
            with open(os.path.join(self.pc_a_cfg, excluded), "w", encoding="utf-8") as f:
                f.write("SENSITIVE-LOCAL-ONLY")

        mgr_a = SettingsBackupManager(config_dir=self.pc_a_cfg, data_dir=self.pc_a_data)
        with patch("utils.security_utils.get_machine_id", return_value="MACHINE-AAA-111"):
            zip_bytes, files = mgr_a.export_bundle_bytes(include_api_keys=True)

        self.assertIn("config/ai_settings.txt", files)
        self.assertIn("config/training_planner/curriculum.md", files)
        for excluded in (".machine_id", "naver_cookies.json", "serial_config.json", "device_info.json"):
            self.assertNotIn(f"config/{excluded}", files)

        # Put pre-existing file in PC-B to verify automatic rollback backup creation
        with open(os.path.join(self.pc_b_cfg, "rules_blog.txt"), "w", encoding="utf-8") as f:
            f.write("OLD PC-B RULE")

        mgr_b = SettingsBackupManager(config_dir=self.pc_b_cfg, data_dir=self.pc_b_data)
        with patch("utils.security_utils.get_machine_id", return_value="MACHINE-BBB-222"):
            res = mgr_b.import_bundle_bytes(zip_bytes, create_rollback=True)
            self.assertTrue(os.path.isfile(res["rollback_path"]))

            with open(os.path.join(self.pc_b_cfg, "ai_settings.txt"), "r", encoding="utf-8") as f:
                raw_ai_b = json.load(f)
            self.assertTrue(raw_ai_b["gemini_api_key"].startswith("OBF:"))
            self.assertNotEqual(raw_ai_b["gemini_api_key"], ai_obf["gemini_api_key"])
            decoded_ai_b = deobfuscate_dict_fields(raw_ai_b)
            self.assertEqual(decoded_ai_b["gemini_api_key"], "AIza-SECRET-GEMINI-KEY")

            with open(os.path.join(self.pc_b_cfg, "user_settings.txt"), "r", encoding="utf-8") as f:
                raw_user_b = json.load(f)
            decoded_user_b = deobfuscate_dict_fields(raw_user_b)
            self.assertEqual(decoded_user_b["naver_client_secret"], "NAVER-SEC-999")
            # Cross-OS path fallback
            self.assertTrue(os.path.isdir(decoded_user_b["blog_manual_folder"]))
            self.assertIn("블로그_카페_수동이미지", decoded_user_b["blog_manual_folder"])

        # ZIP Slip protection
        evil_buf = io.BytesIO()
        with zipfile.ZipFile(evil_buf, "w") as zf:
            zf.writestr("config/../../evil.txt", "pwned")
        with self.assertRaises(ValueError):
            mgr_b.import_bundle_bytes(evil_buf.getvalue(), create_rollback=False)

    def test_3_fernet_serial_encryption(self):
        from cryptography.fernet import InvalidToken

        payload = b"hello-lion-config"
        token = encrypt_for_serial(payload, "lion-1234-abcd")
        self.assertEqual(decrypt_for_serial(token, "LION-1234-ABCD"), payload)
        with self.assertRaises(InvalidToken):
            decrypt_for_serial(token, "LION-9999-XXXX")

    def test_4_cloud_1pc_binding_upload_transfer_and_schema_fallback(self):
        with patch("utils.security_utils.get_machine_id", return_value="MACHINE-AAA-111"):
            with open(os.path.join(self.pc_a_cfg, "rules_common.txt"), "w", encoding="utf-8") as f:
                f.write("COMMON RULE TEST")
            mgr_a = SettingsBackupManager(config_dir=self.pc_a_cfg, data_dir=self.pc_a_data)
            mgr_b = SettingsBackupManager(config_dir=self.pc_b_cfg, data_dir=self.pc_b_data)

        cloud_state = {}

        def fake_post(url, headers=None, json=None, timeout=15):
            fn = url.rsplit("/", 1)[-1]
            p = json or {}
            resp = MagicMock()
            resp.status_code = 200
            resp.content = b"1"
            if fn == "serial_claim_or_verify_device":
                serial = p["p_serial"]
                dev = p["p_device_id"]
                force = bool(p.get("p_force_transfer"))
                rec = cloud_state.get(serial)
                if not rec:
                    cloud_state[serial] = {"device_id": dev, "label": p["p_device_label"], "used": 0, "max": 3, "b64": ""}
                    resp.json.return_value = {"ok": True, "transferred": False, "transfers_used": 0, "max_monthly_transfers": 3}
                elif rec["device_id"] == dev:
                    resp.json.return_value = {"ok": True, "transferred": False, "transfers_used": rec["used"], "max_monthly_transfers": rec["max"]}
                elif not force:
                    resp.json.return_value = {"ok": False, "error": "device_mismatch", "active_device_label": rec["label"], "transfers_used": rec["used"], "max_monthly_transfers": rec["max"]}
                elif rec["used"] >= rec["max"]:
                    resp.json.return_value = {"ok": False, "error": "transfer_limit_exceeded"}
                else:
                    rec["device_id"] = dev
                    rec["label"] = p["p_device_label"]
                    rec["used"] += 1
                    resp.json.return_value = {"ok": True, "transferred": True, "transfers_used": rec["used"], "max_monthly_transfers": rec["max"]}
            elif fn == "serial_upload_config_backup":
                rec = cloud_state.get(p["p_serial"])
                rec["b64"] = p["p_encrypted_b64"]
                resp.json.return_value = {"ok": True}
            elif fn == "serial_download_config_backup":
                rec = cloud_state.get(p["p_serial"])
                resp.json.return_value = {"ok": True, "encrypted_b64": rec["b64"]}
            return resp

        with patch("modules.settings_backup_manager.requests.post", side_effect=fake_post):
            with patch("modules.settings_backup_manager.get_machine_id", return_value="MACHINE-AAA-111"):
                up_res = mgr_a.upload_cloud_backup("LION-TEST-0001")
                self.assertTrue(up_res["ok"])

            with patch("modules.settings_backup_manager.get_machine_id", return_value="MACHINE-BBB-222"):
                # Without force_transfer -> device_mismatch blocked!
                blocked = mgr_b.restore_cloud_backup("LION-TEST-0001", force_transfer=False)
                self.assertFalse(blocked["ok"])
                self.assertEqual(blocked["error"], "device_mismatch")

                # With force_transfer -> transfers binding to PC-B & restores file
                restored = mgr_b.restore_cloud_backup("LION-TEST-0001", force_transfer=True)
                self.assertTrue(restored["ok"])
                self.assertTrue(restored["transferred"])
                self.assertEqual(restored["transfers_used"], 1)
                with open(os.path.join(self.pc_b_cfg, "rules_common.txt"), "r", encoding="utf-8") as f:
                    self.assertEqual(f.read(), "COMMON RULE TEST")

                # Exceeded transfer limit check back on PC-A
                cloud_state["LION-TEST-0001"]["used"] = 3
            with patch("modules.settings_backup_manager.get_machine_id", return_value="MACHINE-AAA-111"):
                over = mgr_a.claim_or_verify_device("LION-TEST-0001", force_transfer=True)
                self.assertFalse(over["ok"])
                self.assertEqual(over["error"], "transfer_limit_exceeded")

        # 404 schema not installed -> safe graceful response
        not_found = MagicMock(status_code=404, content=b"", text="Not Found")
        with patch("modules.settings_backup_manager.requests.post", return_value=not_found):
            r404 = mgr_a.get_binding_status("LION-TEST-0001")
            self.assertFalse(r404["ok"])
            self.assertEqual(r404["error"], "cloud_schema_not_installed")

    def test_5_one_click_start_already_logged_in_and_auto_login_detection(self):
        drive_dir = os.path.join(self.tmp_dir.name, "drive_watch")
        os.makedirs(drive_dir, exist_ok=True)
        done_ev = threading.Event()

        def make_stub(logged_in_initially: bool):
            stub = SimpleNamespace(
                user_data_dir=self.pc_a_data,
                settings={"drive_parent_folder": drive_dir},
                scheduler=SimpleNamespace(running=False, tasks=[SimpleNamespace(platform="blog")], start=MagicMock()),
                drive_auto_post_system=SimpleNamespace(is_running=False),
                mobile_portal=SimpleNamespace(enabled=False, is_configured=lambda: True, is_running=lambda: True, set_enabled=MagicMock(), start=MagicMock()),
                browser_driver=MagicMock() if logged_in_initially else None,
                temp_driver=None,
                _one_click_starting=False,
                _refresh_readiness_bar=MagicMock(side_effect=lambda: done_ev.set()),
            )
            stub._start_scheduler_action = MagicMock(side_effect=lambda: setattr(stub.scheduler, "running", True))
            stub._start_drive_auto_post = MagicMock(side_effect=lambda _p: setattr(stub.drive_auto_post_system, "is_running", True))
            stub.simple_login = MagicMock(side_effect=lambda _p, _e: setattr(
                stub, "temp_driver", SimpleNamespace(current_url="https://blog.naver.com/MyBlog.naver")
            ))
            stub.complete_login = MagicMock(side_effect=lambda _p: (
                setattr(stub, "browser_driver", stub.temp_driver),
                setattr(stub, "temp_driver", None),
            ))
            stub._run_one_click_automation_start = BlogWriterApp._run_one_click_automation_start.__get__(stub, SimpleNamespace)
            return stub

        # Scenario A: Already logged in
        done_ev.clear()
        stub_a = make_stub(logged_in_initially=True)
        page_a = SimpleNamespace(snack_bar=None, update=MagicMock())
        with (
            patch("blog_writer_app.has_configured_ai_key", return_value=True),
            patch("blog_writer_app._is_naver_driver_alive", return_value=True),
        ):
            stub_a._run_one_click_automation_start(page_a, timeout_seconds=1.0, poll_interval=0.01)
            self.assertTrue(done_ev.wait(timeout=3.0))
        stub_a.simple_login.assert_not_called()
        stub_a._start_scheduler_action.assert_called_once()
        stub_a._start_drive_auto_post.assert_called_once()
        stub_a.mobile_portal.set_enabled.assert_called_once_with(True)

        # Scenario B: Not logged in initially -> simple_login opens temp_driver -> auto-detected -> complete_login -> all started
        done_ev.clear()
        stub_b = make_stub(logged_in_initially=False)
        page_b = SimpleNamespace(snack_bar=None, update=MagicMock())
        with (
            patch("blog_writer_app.has_configured_ai_key", return_value=True),
            patch("blog_writer_app._is_naver_driver_alive", side_effect=lambda s: getattr(s, "browser_driver", None) is not None),
        ):
            stub_b._run_one_click_automation_start(page_b, timeout_seconds=2.0, poll_interval=0.01)
            self.assertTrue(done_ev.wait(timeout=3.0))
        stub_b.simple_login.assert_called_once()
        stub_b.complete_login.assert_called_once()
        stub_b._start_scheduler_action.assert_called_once()
        stub_b._start_drive_auto_post.assert_called_once()

    def test_6_short_video_band_only_routing_and_extension_preservation(self):
        import sys
        import types

        portal_cfg = os.path.join(self.pc_a_cfg, "portal_config.json")
        captured_blog_files = []
        captured_band_files = []
        captured_cafe_files = []

        def fake_blog_post(page, topic, content_str, target_folder=None, **kwargs):
            if target_folder and os.path.isdir(target_folder):
                captured_blog_files.extend(sorted(os.listdir(target_folder)))
            return True

        fake_app = SimpleNamespace(
            browser_lock=threading.RLock(),
            is_browser_busy=False,
            browser_driver=MagicMock(current_url="https://blog.naver.com/mygym/999"),
            page_ref=None,
            base_dir=self.pc_a_data,
            settings={
                "band_url": "https://band.us/band/555",
                "band_sheet_url": "",
                "cafe_url": "https://cafe.naver.com/test",
                "cafe_menu_id": "1",
            },
            scheduler=SimpleNamespace(running=False, paused=False, tasks=[]),
            ai_handler=MagicMock(),
            update_activity_time=MagicMock(),
            select_sequential_topic=MagicMock(return_value="주제"),
            _get_time_based_task_type=MagicMock(return_value="regular"),
            _execute_unified_blog_posting=MagicMock(side_effect=fake_blog_post),
            get_or_create_driver=MagicMock(),
        )
        fake_app.get_or_create_driver.return_value = fake_app.browser_driver
        fake_app.ai_handler.generate_platform_content.return_value = {
            "title": "짧은 영상 테스트",
            "content": "현장 소식입니다",
            "tags": "수련",
        }

        client = MobilePortalClient(app=fake_app, config_path=portal_cfg)

        img_resp = MagicMock(status_code=200, content=b"jpg-data-123")
        vid_resp = MagicMock(status_code=200, content=b"V" * 614400)  # ~600KB = 3 units

        band_mod = types.ModuleType("naver_band_auto")
        band_cls = MagicMock()
        band_cls.return_value.post_to_band.side_effect = lambda url, c, image_paths=None, **kw: (
            captured_band_files.extend(os.path.basename(p) for p in (image_paths or [])) or True
        )
        band_mod.NaverBandAutomation = band_cls

        cafe_mod = types.ModuleType("naver_cafe_auto")
        cafe_cls = MagicMock()
        cafe_cls.return_value.post_to_cafe.side_effect = lambda url, mid, title, c, image_paths=None: (
            captured_cafe_files.extend(os.path.basename(p) for p in (image_paths or [])) or True
        )
        cafe_mod.NaverCafeAutomation = cafe_cls

        img_handler_mod = types.ModuleType("modules.news_poster.image_handler")
        img_handler_mod.ImageHandler = MagicMock(side_effect=RuntimeError("skip watermark in test"))

        with (
            patch("modules.mobile_portal_client.get_data_dir", return_value=self.pc_a_data),
            patch("modules.mobile_portal_client.requests.get", side_effect=[img_resp, vid_resp]),
            patch.object(client, "_delete_storage_objects") as mock_del,
            patch("modules.onboarding_helper._is_naver_driver_alive", return_value=True),
            patch.dict(sys.modules, {
                "naver_band_auto": band_mod,
                "naver_cafe_auto": cafe_mod,
                "modules.news_poster.image_handler": img_handler_mod,
            }),
        ):
            summary = client._run_instant_photo_post(
                platforms=["blog", "band", "cafe"],
                memo="유치부 수련 짧은 영상",
                photo_paths=["s/t/j1/001.jpg", "s/t/j1/002.mp4"],
                cmd_id="vidcmd1",
            )
            mock_del.assert_called_once_with(["s/t/j1/001.jpg", "s/t/j1/002.mp4"])

        # Blog & Cafe receive ONLY images; Band receives BOTH image + .mp4 video!
        self.assertEqual(captured_blog_files, ["mobile_001.jpg"])
        self.assertEqual(captured_cafe_files, ["mobile_001.jpg"])
        self.assertEqual(captured_band_files, ["mobile_001.jpg", "mobile_002.mp4"])
        self.assertIn("사진 1장 · 영상 1개", summary)

        q = client.get_monthly_photo_quota()
        self.assertEqual(q["photos_used"], 1)
        self.assertEqual(q["videos_used"], 1)
        self.assertGreater(q["used"], 1)  # 1 photo + 3 traffic units for 600KB video = 4

    def test_7_drive_watch_page_none_safety_and_button_not_locked_on_fail(self):
        drive_dir = os.path.join(self.tmp_dir.name, "drive_fail_test")
        os.makedirs(drive_dir, exist_ok=True)
        start_btn = SimpleNamespace(bgcolor="", text="🚀 자동 감지 시작", disabled=False)
        stop_btn = SimpleNamespace(bgcolor="", disabled=True)
        status_txt = SimpleNamespace(value="상태: 정지됨", color="")
        stub = SimpleNamespace(
            settings={"drive_parent_folder": drive_dir},
            drive_auto_post_system=SimpleNamespace(
                is_running=False,
                configure=MagicMock(),
                scan_and_add_subfolders=MagicMock(return_value=[]),
                start=MagicMock(return_value=False),
                stop=MagicMock(),
            ),
            drive_auto_start_btn=start_btn,
            drive_auto_stop_btn=stop_btn,
            drive_auto_status_text=status_txt,
        )
        start_fn = BlogWriterApp._start_drive_auto_post.__get__(stub, SimpleNamespace)
        stop_fn = BlogWriterApp._stop_drive_auto_post.__get__(stub, SimpleNamespace)

        # 1) Empty subfolders -> page=None safe, start_btn stays unlocked
        start_fn(None)
        self.assertFalse(start_btn.disabled)
        self.assertEqual(start_btn.text, "🚀 자동 감지 시작")

        # 2) Non-empty subfolders, start() returns False -> start_btn stays unlocked
        stub.drive_auto_post_system.scan_and_add_subfolders.return_value = [{"name": "1시부"}]
        start_fn(None)
        self.assertFalse(start_btn.disabled)

        # 3) start() succeeds -> start_btn locks & stop(None) resets safely
        stub.drive_auto_post_system.start.return_value = True
        start_fn(None)
        self.assertTrue(start_btn.disabled)
        self.assertEqual(start_btn.text, "감시 중...")
        stop_fn(None)
        stub.drive_auto_post_system.stop.assert_called_once()
        self.assertFalse(start_btn.disabled)

    def test_8_cafe_title_input_and_scheduler_traceback_safety(self):
        import ast
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo_root, "naver_cafe_auto.py"), "r", encoding="utf-8") as f:
            cafe_src = f.read()
        self.assertIn("title_input = None", cafe_src)
        self.assertIn("if title_input is None:", cafe_src)

        with open(os.path.join(repo_root, "blog_writer_app.py"), "r", encoding="utf-8") as f:
            tree = ast.parse(f.read())
        handler_node = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "handle_scheduled_task":
                handler_node = node
                break
        self.assertIsNotNone(handler_node)
        local_traceback_imports = [
            n for n in ast.walk(handler_node)
            if isinstance(n, ast.Import) and any(a.name == "traceback" for a in n.names)
        ]
        self.assertEqual(local_traceback_imports, [])


if __name__ == "__main__":
    unittest.main()
