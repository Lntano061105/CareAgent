import http.client
import json
import threading
import time
import unittest
import uuid
from pathlib import Path

from smartcare_agent import create_default_agent
from smartcare_agent.dashboard import DashboardApplication, build_parser, create_dashboard_server
from smartcare_agent.maintenance import SKILL_RESET_CONFIRMATION
from smartcare_agent.model_gateway import NullTextModel


class DashboardTests(unittest.TestCase):
    def setUp(self):
        test_temp_root = Path(__file__).resolve().parents[1] / ".test_tmp"
        test_temp_root.mkdir(exist_ok=True)
        self.db = test_temp_root / f"dashboard_{uuid.uuid4().hex}.db"
        self.agent = create_default_agent(
            self.db,
            model=NullTextModel(),
            skill_model=NullTextModel(),
        )

    def tearDown(self):
        self.agent.close()
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.db}{suffix}").unlink(missing_ok=True)

    def test_dashboard_parser_supports_explicit_skill_only_reset(self):
        args = build_parser().parse_args([
            "--clear-skills-on-start",
            "--confirm-clear-skills",
            SKILL_RESET_CONFIRMATION,
        ])
        self.assertTrue(args.clear_skills_on_start)
        self.assertEqual(args.confirm_clear_skills, SKILL_RESET_CONFIRMATION)

    def test_offline_interaction_exposes_conversation_run_episode_and_safety(self):
        application = DashboardApplication(self.agent, offline=True)
        try:
            record = application.submit_interaction("记录血压 128/78", "dashboard_user")
            completed = application.wait_interaction(record["id"], timeout=5)
            self.assertIsNotNone(completed)
            self.assertEqual(completed["status"], "completed")

            snapshot = application.snapshot("dashboard_user")
            self.assertEqual(len(snapshot["conversation"]["messages"]), 2)
            self.assertEqual(len(snapshot["runs"]), 1)
            self.assertEqual(len(snapshot["episodes"]), 1)
            self.assertEqual(snapshot["counts"]["measurements"], 1)
            self.assertTrue(snapshot["boundaries"]["emergency_triage_before_model"])
            self.assertFalse(snapshot["boundaries"]["board_voice"]["enabled"])
            self.assertTrue(snapshot["model_configuration"]["offline"])

            emergency = application.submit_interaction(
                "我突然胸痛而且喘不上气",
                "dashboard_user",
                session_id=completed["session_id"],
            )
            self.assertEqual(emergency["acknowledgement"]["kind"], "emergency")
            self.assertIn("急救", emergency["acknowledgement"]["text"])
            emergency_result = application.wait_interaction(emergency["id"], timeout=5)
            self.assertEqual(emergency_result["status"], "completed")
            self.assertEqual(emergency_result["result"]["risk_level"], "emergency")
            self.assertEqual(emergency_result["result"]["tool_calls"], [])
        finally:
            application.close()

    def test_long_interaction_returns_acknowledgement_before_final_result(self):
        application = DashboardApplication(self.agent, offline=True)
        original_run = self.agent.run
        started = threading.Event()
        release = threading.Event()

        def slow_run(request, progress_callback=None):
            started.set()
            if progress_callback:
                progress_callback(
                    "这项能力正在后台准备，完成或失败都会告诉您。",
                    "capability_building",
                )
            release.wait(timeout=3)
            return original_run(request, progress_callback=progress_callback)

        self.agent.run = slow_run
        try:
            submitted = application.submit_interaction(
                "记录血压128/78",
                "progress_user",
            )
            self.assertEqual(submitted["status"], "queued")
            self.assertIn("马上告诉您结果", submitted["acknowledgement"]["text"])
            self.assertTrue(started.wait(timeout=1))

            processing = application.get_interaction(submitted["id"])
            self.assertEqual(processing["status"], "processing")
            self.assertEqual(processing["stage"], "capability_building")
            self.assertIn("后台准备", processing["acknowledgement"]["text"])

            snapshot = application.snapshot("progress_user", select_latest_session=False)
            self.assertEqual(snapshot["interactions"][0]["acknowledgement"]["kind"], "progress")

            release.set()
            completed = application.wait_interaction(submitted["id"], timeout=5)
            self.assertEqual(completed["status"], "completed")
            self.assertTrue(completed["result"]["answer"])
        finally:
            release.set()
            application.close()
            self.agent.run = original_run

    def test_http_dashboard_accepts_async_chat_and_preserves_explicit_new_session(self):
        server, application = create_dashboard_server(
            self.agent,
            host="127.0.0.1",
            port=0,
            offline=True,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address[:2]
        connection = http.client.HTTPConnection(host, port, timeout=3)
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read())["status"], "ok")

            body = json.dumps({
                "text": "我今年72岁",
                "user_id": "http_user",
                "session_id": None,
            }, ensure_ascii=False).encode("utf-8")
            connection.request(
                "POST",
                "/api/chat",
                body=body,
                headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 202)
            interaction_id = json.loads(response.read())["id"]

            terminal = None
            deadline = time.time() + 5
            while time.time() < deadline:
                connection.request("GET", f"/api/interactions/{interaction_id}")
                response = connection.getresponse()
                terminal = json.loads(response.read())
                if terminal["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.02)
            self.assertEqual(terminal["status"], "completed")

            connection.request("GET", "/api/state?user_id=http_user&new_session=1")
            response = connection.getresponse()
            state = json.loads(response.read())
            self.assertIsNone(state["selected_session_id"])
            self.assertEqual(state["conversation"]["messages"], [])
            self.assertEqual(len(state["conversation"]["sessions"]), 1)
        finally:
            connection.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            application.close()

    def test_snapshot_redacts_sensitive_build_event_fields(self):
        application = DashboardApplication(self.agent, offline=True)
        try:
            job_id = self.agent.repository.create_capability_job(
                "redaction_user",
                "创建一个虚构测试技能",
                "redaction_test",
                "declarative_workflow",
                {},
            )
            secret = "FAKE-SECRET-FOR-DASHBOARD-TEST"
            self.agent.repository.add_capability_build_event(
                job_id,
                "model_call",
                "failed",
                {
                    "api_key": secret,
                    "nested": {"authorization": f"Bearer {secret}"},
                    "safe_field": "visible",
                },
            )
            payload = json.dumps(application.snapshot("redaction_user"), ensure_ascii=False)
            self.assertNotIn(secret, payload)
            self.assertIn("[redacted]", payload)
            self.assertIn("visible", payload)
        finally:
            application.close()

    def test_notification_is_exposed_as_text_and_marked_displayed(self):
        application = DashboardApplication(self.agent, offline=True)
        try:
            notification_id = self.agent.capabilities.notifications.publish(
                "notification_user",
                "提醒您，现在该吃饭了。",
                "scheduled_reminder",
            )

            snapshot = application.snapshot("notification_user")
            notification = snapshot["notifications"][0]
            self.assertEqual(notification["id"], notification_id)
            self.assertEqual(notification["status"], "queued")
            self.assertEqual(notification["channel"], "notification")
            self.assertEqual(
                notification["deliveries"],
                [{
                    "channel": "text",
                    "status": "queued",
                    "queued_at": notification["deliveries"][0]["queued_at"],
                    "delivered_at": None,
                    "error": None,
                }],
            )

            displayed = application.mark_notification_displayed(
                notification_id,
                "notification_user",
            )
            self.assertEqual(displayed["status"], "delivered")
            self.assertEqual(displayed["deliveries"][0]["channel"], "text")
            self.assertEqual(displayed["deliveries"][0]["status"], "delivered")
            self.assertIsNotNone(displayed["deliveries"][0]["delivered_at"])
            self.assertIsNone(
                application.mark_notification_displayed(notification_id, "different_user")
            )
        finally:
            application.close()

    def test_http_dashboard_acknowledges_page_notification_delivery(self):
        server, application = create_dashboard_server(
            self.agent,
            host="127.0.0.1",
            port=0,
            offline=True,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address[:2]
        connection = http.client.HTTPConnection(host, port, timeout=3)
        notification_id = self.agent.capabilities.notifications.publish(
            "http_notification_user",
            "提醒您，现在该吃饭了。",
            "scheduled_reminder",
        )
        try:
            body = json.dumps({"user_id": "http_notification_user"}).encode("utf-8")
            connection.request(
                "POST",
                f"/api/notifications/{notification_id}/displayed",
                body=body,
                headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            delivered = json.loads(response.read())
            self.assertEqual(delivered["status"], "delivered")
            self.assertEqual(delivered["deliveries"][0]["status"], "delivered")
        finally:
            connection.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            application.close()

    def test_dashboard_presents_a_plain_language_story_and_hides_technical_detail(self):
        application = DashboardApplication(self.agent, offline=True)
        try:
            html = application.index_html.decode("utf-8")
            self.assertIn("这一轮，它做了什么？", html)
            self.assertIn("它记住了什么，又学会了什么？", html)
            self.assertIn("供专家核验的技术信息", html)
            self.assertIn("SmartCare · 已先回应", html)
            self.assertIn("已经先回应，完成后再告诉结果", html)
            self.assertIn("新的主动提醒", html)
            self.assertIn("板卡语音未启动", html)
            self.assertIn("待唤醒", html)
            self.assertIn("录音中", html)
            self.assertIn("工作中", html)
            self.assertIn("回答中", html)
            self.assertIn("data-voice-stage=\"waiting\"", html)
            self.assertIn("/api/notifications/", html)
            self.assertIn("aria-live=\"polite\"", html)
            self.assertIn("本轮关键内容", html)
            self.assertIn("由谁完成", html)
            self.assertIn("验证状态", html)
            self.assertIn("查看本步原始证据", html)
            self.assertIn("旧版本流程", html)
            self.assertIn("schedule_created", html)
            self.assertIn("dialogue_simulation", html)
            self.assertIn("模拟用户连续使用", html)
            self.assertIn("虚构用户多轮测试器", html)
            self.assertIn("<details class=\"more\">", html)
            self.assertNotIn("评估与审计", html)
            self.assertNotIn("data-view=", html)
            self.assertNotIn("traceMetrics", html)
        finally:
            application.close()


if __name__ == "__main__":
    unittest.main()
