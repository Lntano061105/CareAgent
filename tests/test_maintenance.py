import sqlite3
import time
import unittest
import uuid
from pathlib import Path

from smartcare_agent import AgentRequest, create_default_agent
from smartcare_agent.maintenance import (
    ALL_RUNTIME_TABLES_DELETE_ORDER,
    prepare_fresh_dashboard_database,
    prepare_skill_reset_database,
    runtime_data_counts,
    skill_runtime_data_counts,
)
from smartcare_agent.model_gateway import NullTextModel


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp_root = Path(__file__).resolve().parents[1] / ".test_tmp"
        self.temp_root.mkdir(exist_ok=True)
        self.db = self.temp_root / f"full_reset_{uuid.uuid4().hex}.db"
        self.backup_root = self.temp_root / f"full_reset_backup_{uuid.uuid4().hex}"

    def tearDown(self):
        for path in (self.db, self.backup_root / self.db.name):
            for suffix in ("", "-wal", "-shm"):
                Path(f"{path}{suffix}").unlink(missing_ok=True)
        if self.backup_root.exists():
            self.backup_root.rmdir()

    def test_fresh_start_backs_up_and_clears_every_runtime_table(self):
        agent = create_default_agent(
            self.db,
            model=NullTextModel(),
            skill_model=NullTextModel(),
        )
        repository = agent.repository
        user_id = "reset_user"
        agent.run(AgentRequest("记录血压128/78", user_id=user_id))
        repository.upsert_profile(user_id, "preference", "address", "张阿姨")
        repository.add_fact(user_id, "preference", "喜欢听戏曲")
        repository.add_medication(user_id, "测试药物", "一片", "每日一次")
        repository.add_checkup(user_id, "虚构体检记录")
        repository.add_lifestyle_event(user_id, "walking", {"minutes": 20})
        reminder_id = repository.add_reminder(user_id, "下楼散步", "晚上7点")
        job_id = repository.create_capability_job(
            user_id, "测试新能力", "test_capability", "declarative_workflow", {}
        )
        repository.add_capability_build_event(job_id, "sandbox_test", "completed", {})
        repository.add_capability_usage(user_id, "test_capability", 1, "test", True)
        repository.upsert_capability_state(user_id, "test_capability", "counter", 1)
        repository.activate_dynamic_capability(
            "test_capability", "declarative_workflow", {"title": "测试能力"}
        )
        repository.add_scheduled_event(
            user_id,
            "test_capability",
            time.time() + 3600,
            {"title": "测试调度"},
            source_id=reminder_id,
        )
        notification_id = repository.add_notification(user_id, "queue", "test", "测试通知")
        repository.add_notification_delivery(notification_id, "text")
        repository.log_care(user_id, "test", "topic", "测试关怀")
        candidate_id = repository.add_strategy_candidate(
            "test_strategy", {"tools": []}, [], 1.0
        )
        repository.add_replay_result(candidate_id, 0.5, 0.8, 0, {})
        repository.promote_candidate(candidate_id, "test_strategy", {"tools": []})
        agent.close()

        result = prepare_fresh_dashboard_database(
            self.temp_root,
            Path(self.db.name),
            self.backup_root,
        )

        self.assertTrue(Path(result["backup"]).is_file())
        self.assertGreater(result["rows_cleared"], 0)
        self.assertTrue(all(result["before"][table] > 0 for table in ALL_RUNTIME_TABLES_DELETE_ORDER))
        self.assertTrue(all(value == 0 for value in result["after"].values()))

        connection = sqlite3.connect(self.db)
        try:
            self.assertTrue(all(value == 0 for value in runtime_data_counts(connection).values()))
        finally:
            connection.close()

        backup_connection = sqlite3.connect(result["backup"])
        try:
            self.assertEqual(runtime_data_counts(backup_connection), result["before"])
        finally:
            backup_connection.close()

    def test_skill_reset_clears_capabilities_but_preserves_health_and_conversation(self):
        agent = create_default_agent(
            self.db,
            model=NullTextModel(),
            skill_model=NullTextModel(),
        )
        repository = agent.repository
        user_id = "skill_reset_user"
        agent.run(AgentRequest("记录血压128/78", user_id=user_id))
        repository.upsert_profile(user_id, "preference", "address", "张阿姨")
        reminder_id = repository.add_reminder(user_id, "下楼散步", "5分钟后")
        job_id = repository.create_capability_job(
            user_id, "5分钟后提醒我下楼散步", "active_health_reminder", "scheduled_voice_notification", {}
        )
        repository.add_capability_build_event(job_id, "hot_load", "completed", {})
        repository.add_capability_usage(user_id, "active_health_reminder", 1, "schedule", True)
        repository.upsert_capability_state(user_id, "active_health_reminder", "test", True)
        repository.activate_dynamic_capability(
            "active_health_reminder", "scheduled_voice_notification", {"kind": "reminder"}
        )
        repository.add_scheduled_event(
            user_id,
            "active_health_reminder",
            time.time() + 300,
            {"title": "下楼散步"},
            source_id=reminder_id,
        )
        skill_notification = repository.add_notification(
            user_id, "notification", "capability_created", "提醒能力已经创建"
        )
        repository.add_notification_delivery(skill_notification, "text")
        retained_notification = repository.add_notification(
            user_id, "notification", "proactive_care", "普通关怀通知"
        )
        repository.add_notification_delivery(retained_notification, "text")
        agent.close()

        result = prepare_skill_reset_database(self.temp_root, Path(self.db.name))

        self.assertGreater(result["rows_cleared"], 0)
        connection = sqlite3.connect(self.db)
        try:
            self.assertTrue(all(value == 0 for value in skill_runtime_data_counts(connection).values()))
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM health_measurements").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM health_profile").fetchone()[0], 1)
            notifications = connection.execute(
                "SELECT event_type FROM notifications ORDER BY created_at"
            ).fetchall()
            self.assertEqual(notifications, [("proactive_care",)])
        finally:
            connection.close()

    def test_voice_container_uses_host_local_timezone_for_reminder_scheduling(self):
        script = (
            Path(__file__).resolve().parents[1]
            / "scripts"
            / "run_iflytek_dashboard_container.sh"
        ).read_text(encoding="utf-8")

        self.assertIn("--volume /etc/localtime:/etc/localtime:ro", script)


if __name__ == "__main__":
    unittest.main()
