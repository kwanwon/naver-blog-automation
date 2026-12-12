# -*- coding: utf-8 -*-
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from modules.ai_experts.base_expert import BaseAIExpert
from modules.mobile_portal_client import MobilePortalClient


class DummyTask:
    def __init__(self, platform, task_type="regular", is_completed=False, last_status="ready", data=None):
        self.platform = platform
        self.task_type = task_type
        self.is_completed = is_completed
        self.last_status = last_status
        self.data = data or {}


class TestMobilePortalStage12(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.data_dir = os.path.join(self.tmp_dir.name, "data")
        self.config_dir = os.path.join(self.tmp_dir.name, "config")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.config_dir, exist_ok=True)
        self.portal_cfg = os.path.join(self.config_dir, "portal_config.json")

        self.app = SimpleNamespace(
            browser_lock=threading.RLock(),
            is_browser_busy=False,
            browser_driver=None,
            page_ref=None,
            base_dir=self.tmp_dir.name,
            settings={
                "band_url": "https://band.us/band/123456",
                "band_sheet_url": "",
                "cafe_url": "https://cafe.naver.com/testcafe",
                "cafe_menu_id": "1",
                "drive_parent_folder": self.tmp_dir.name,
                "idle_visit_count": 3,
                "idle_min_interval": 1,
                "idle_max_interval": 2,
                "idle_do_like": True,
                "idle_use_ai_comment": True,
                "idle_use_ai_reply": True,
            },
            scheduler=SimpleNamespace(
                running=False,
                paused=False,
                paused_by_special=False,
                daily_auto_enabled=False,
                daily_start_time="07:00",
                tasks=[],
                start=MagicMock(),
                stop=MagicMock(),
                pause=MagicMock(),
                resume=MagicMock(),
            ),
            drive_auto_post_system=SimpleNamespace(is_running=False, start=MagicMock(return_value=True), stop=MagicMock()),
            ai_handler=MagicMock(),
            select_sequential_topic=MagicMock(return_value="테스트 주제"),
            update_activity_time=MagicMock(),
            _get_time_based_task_type=MagicMock(return_value="regular"),
            _execute_unified_blog_posting=MagicMock(return_value=True),
            get_or_create_driver=MagicMock(),
            _start_scheduler_action=MagicMock(),
            _stop_scheduler_action=MagicMock(),
            _pause_scheduler_action=MagicMock(),
            _resume_scheduler_action=MagicMock(),
        )
        self.client = MobilePortalClient(app=self.app, config_path=self.portal_cfg)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_case1_not_logged_in_preserves_photos_in_pending(self):
        fake_resp = MagicMock(status_code=200, content=b"fake-jpg-bytes")
        with (
            patch("modules.mobile_portal_client.get_data_dir", return_value=self.data_dir),
            patch("modules.mobile_portal_client.requests.get", return_value=fake_resp),
            patch.object(self.client, "_delete_storage_objects") as mock_del,
            patch("modules.onboarding_helper._is_naver_driver_alive", return_value=False),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self.client._run_instant_photo_post(
                    platforms=["blog", "band"],
                    memo="초등부 수련 현장",
                    photo_paths=["s/t/j/001.jpg", "s/t/j/002.jpg"],
                    reporter_mode=False,
                    cmd_id="cmd1234",
                )
            self.assertIn("보관", str(ctx.exception))
            mock_del.assert_called_once_with(["s/t/j/001.jpg", "s/t/j/002.jpg"])

            pending = self.client.collect_pc_status()["pending_photos"]
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["photo_count"], 2)
            self.assertEqual(pending[0]["remaining_platforms"], ["blog", "band"])
            self.assertEqual(pending[0]["memo"], "초등부 수련 현장")

    def test_case2_partial_failure_retries_only_remaining_platform_and_cleans_up(self):
        fake_resp = MagicMock(status_code=200, content=b"fake-jpg-bytes")
        blog_driver = MagicMock()
        blog_driver.current_url = "https://blog.naver.com/mygym/2233445566"
        self.app.browser_driver = blog_driver
        self.app.get_or_create_driver.return_value = blog_driver
        self.app.ai_handler.generate_platform_content.return_value = {
            "title": "오늘의 수련 소식",
            "content": "본문 내용",
            "tags": "합기도, 수련",
        }

        band_mod = types.ModuleType("naver_band_auto")
        mock_band_cls = MagicMock()
        mock_band_cls.return_value.post_to_band.side_effect = [False, True]
        band_mod.NaverBandAutomation = mock_band_cls

        with (
            patch("modules.mobile_portal_client.get_data_dir", return_value=self.data_dir),
            patch("modules.mobile_portal_client.requests.get", return_value=fake_resp),
            patch.object(self.client, "_delete_storage_objects"),
            patch("modules.onboarding_helper._is_naver_driver_alive", return_value=True),
            patch.dict(sys.modules, {"naver_band_auto": band_mod}),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self.client._run_instant_photo_post(
                    platforms=["blog", "band"],
                    memo="오늘 심사 현장",
                    photo_paths=["s/t/j/001.jpg"],
                    cmd_id="cmd5678",
                )
            msg = str(ctx.exception)
            self.assertIn("https://blog.naver.com/mygym/2233445566", msg)
            self.assertIn("밴드 ❌", msg)

            pending = self.client._list_pending_photo_jobs()
            self.assertEqual(len(pending), 1)
            pid = pending[0]["pending_id"]
            self.assertEqual(pending[0]["remaining_platforms"], ["band"])
            self.assertEqual(pending[0]["succeeded_platforms"], ["blog"])
            self.assertEqual(self.app._execute_unified_blog_posting.call_count, 1)

            retry_msg = self.client._retry_pending_photo_job(pid)
            self.assertIn("재발행 완료", retry_msg)
            self.assertIn("밴드 ✅", retry_msg)
            # Blog was NOT executed again during retry
            self.assertEqual(self.app._execute_unified_blog_posting.call_count, 1)
            self.assertEqual(self.client._list_pending_photo_jobs(), [])

    def test_case3_download_failure_does_not_delete_cloud_photos(self):
        ok_resp = MagicMock(status_code=200, content=b"jpg1")
        fail_resp = MagicMock(status_code=500, content=b"")
        with (
            patch("modules.mobile_portal_client.get_data_dir", return_value=self.data_dir),
            patch("modules.mobile_portal_client.requests.get", side_effect=[ok_resp, fail_resp, fail_resp, fail_resp, fail_resp]),
            patch.object(self.client, "_delete_storage_objects") as mock_del,
        ):
            with self.assertRaises(RuntimeError):
                self.client._run_instant_photo_post(
                    platforms=["blog"],
                    memo="테스트",
                    photo_paths=["s/t/j/001.jpg", "s/t/j/002.jpg"],
                    cmd_id="cmd_dl_fail",
                )
            mock_del.assert_not_called()
            self.assertEqual(self.client._list_pending_photo_jobs(), [])

    def test_case4_pending_id_sanitization_and_discard(self):
        for bad_id in ("../etc", "a/b", "..", "", "bad id with space"):
            with self.assertRaises(ValueError):
                self.client._sanitize_pending_id(bad_id)

        with patch("modules.mobile_portal_client.get_data_dir", return_value=self.data_dir):
            job_dir = os.path.join(self.data_dir, "portal_pending", "job_test_001")
            self.client._save_pending_meta(job_dir, {
                "pending_id": "job_test_001",
                "created_at": "2026-12-12T10:00:00",
                "memo": "삭제 테스트",
                "remaining_platforms": ["blog"],
                "photo_files": [],
            })
            self.assertEqual(len(self.client._list_pending_photo_jobs()), 1)
            out = self.client._discard_pending_photo_job("job_test_001")
            self.assertIn("삭제", out)
            self.assertFalse(os.path.exists(job_dir))

    def test_case5_collect_pc_status_progress_and_drive_state(self):
        with (
            patch("modules.mobile_portal_client.get_data_dir", return_value=self.data_dir),
            patch("modules.onboarding_helper._is_naver_driver_alive", return_value=True),
        ):
            # 1) Empty
            self.app.scheduler.tasks = []
            st = self.client.collect_pc_status()
            self.assertEqual(st["next_task_summary"], "등록된 작업 없음")
            self.assertEqual(st["scheduler_progress"], "0/0")
            self.assertFalse(st["drive_watching"])

            # 2) Running task
            self.app.scheduler.tasks = [
                DummyTask("blog", is_completed=True, last_status="completed"),
                DummyTask("blog", is_completed=False, last_status="running"),
                DummyTask("cafe", is_completed=False, last_status="ready"),
            ]
            self.app.drive_auto_post_system.is_running = True
            st = self.client.collect_pc_status()
            self.assertEqual(st["next_task_summary"], "1/3 · 진행중: 블로그")
            self.assertTrue(st["drive_watching"])

            # 3) Wait task -> following platform
            self.app.scheduler.tasks = [
                DummyTask("blog", is_completed=True, last_status="completed"),
                DummyTask("wait", is_completed=False, last_status="waiting", data={"target_time": "15:00"}),
                DummyTask("cafe", is_completed=False, last_status="ready"),
            ]
            st = self.client.collect_pc_status()
            self.assertEqual(st["next_task_summary"], "1/3 · 15:00 대기→카페")

            # 4) All completed with daily_auto_enabled
            for t in self.app.scheduler.tasks:
                t.is_completed = True
            self.app.scheduler.daily_auto_enabled = True
            self.app.scheduler.daily_start_time = "07:00"
            st = self.client.collect_pc_status()
            self.assertEqual(st["next_task_summary"], "3/3 완료 · 내일 07:00")

    def test_case6_action_payload_remote_controls(self):
        # pause/resume guards
        self.app.scheduler.running = False
        with self.assertRaises(RuntimeError):
            self.client._dispatch_command("start_scheduler", {"action": "pause_scheduler"})

        self.app.scheduler.running = True
        self.app.scheduler.paused = False
        self.assertIn("일시정지", self.client._dispatch_command("start_scheduler", {"action": "pause_scheduler"}))
        self.app._pause_scheduler_action.assert_called_once()

        self.app.scheduler.paused = True
        self.assertIn("재개", self.client._dispatch_command("start_scheduler", {"action": "resume_scheduler"}))
        self.app._resume_scheduler_action.assert_called_once()

        # drive watch start/stop
        def start_drive(_page):
            self.app.drive_auto_post_system.is_running = True

        def stop_drive(_page):
            self.app.drive_auto_post_system.is_running = False

        self.app._start_drive_auto_post = start_drive
        self.app._stop_drive_auto_post = stop_drive
        self.assertIn("켰", self.client._dispatch_command("start_scheduler", {"action": "start_drive_watch"}))
        self.assertTrue(self.app.drive_auto_post_system.is_running)
        self.assertIn("껐", self.client._dispatch_command("start_scheduler", {"action": "stop_drive_watch"}))
        self.assertFalse(self.app.drive_auto_post_system.is_running)

        # direct command_type dispatch (new official Supabase portal_create_command whitelist)
        self.assertIn("켰", self.client._dispatch_command("start_drive_watch", {}))
        self.assertTrue(self.app.drive_auto_post_system.is_running)
        self.assertIn("껐", self.client._dispatch_command("stop_drive_watch", {}))
        self.assertFalse(self.app.drive_auto_post_system.is_running)

        self.app.scheduler.paused = False
        self.assertIn("일시정지", self.client._dispatch_command("pause_scheduler", {}))
        self.app.scheduler.paused = True
        self.assertIn("재개", self.client._dispatch_command("resume_scheduler", {}))

        with patch.object(self.client, "_retry_pending_photo_job", return_value="보관 재시도 완료") as mock_retry, \
             patch.object(self.client, "_discard_pending_photo_job", return_value="보관 삭제 완료") as mock_discard:
            self.assertEqual(self.client._dispatch_command("retry_pending", {"pending_id": "p9"}), "보관 재시도 완료")
            mock_retry.assert_called_once_with("p9")
            self.assertEqual(self.client._dispatch_command("discard_pending", {"pending_id": "p9"}), "보관 삭제 완료")
            mock_discard.assert_called_once_with("p9")

        # idle activity command
        fake_reply_mod = types.ModuleType("naver_blog_comment_reply")
        fake_reply_cls = MagicMock()
        fake_reply_cls.return_value.process_all_unanswered_comments.return_value = 2
        fake_reply_mod.NaverBlogCommentReply = fake_reply_cls

        fake_idle_mod = types.ModuleType("modules.idle_activity")
        fake_idle_cls = MagicMock()
        fake_idle_cls.return_value.visit_and_interact.return_value = True
        fake_idle_mod.IdleActivity = fake_idle_cls

        with (
            patch("modules.onboarding_helper._is_naver_driver_alive", return_value=True),
            patch.dict(sys.modules, {
                "naver_blog_comment_reply": fake_reply_mod,
                "modules.idle_activity": fake_idle_mod,
            }),
        ):
            out = self.client._dispatch_command("start_scheduler", {"action": "run_idle_activity"})
            self.assertIn("답글 2건", out)
            self.assertIn("이웃방문 3회", out)

    def test_case7_reporter_prompt_etc_and_prep_stage(self):
        expert = BaseAIExpert(use_dummy=True)
        sys_msg, _ = expert.build_reporter_prompt(
            platform="blog",
            topic="도장 앞마당 미니 운동회 준비",
            event_type="기타",
            event_stage="⏳ 시작 전·준비",
        )
        self.assertIn("별도 지정 행사 없음", sys_msg)
        self.assertIn("시작 전·준비", sys_msg)
        self.assertIn("준비 현장 분위기 중심", sys_msg)


if __name__ == "__main__":
    unittest.main()
