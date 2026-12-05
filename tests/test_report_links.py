import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from fastapi import Response

from app import main


class ImmediateThread:
    def __init__(self, target, args=(), daemon=None):
        self.target = target
        self.args = args

    def start(self):
        self.target(*self.args)


class FakeReportTaskStorage:
    def __init__(self):
        self.tasks = {}

    def migrate(self):
        return None

    def check(self):
        return None

    def create_or_get(self, task, idempotency_key):
        for item in self.tasks.values():
            if idempotency_key and item.get("idempotencyKey") == idempotency_key:
                return item, False
        task = {**task, "idempotencyKey": idempotency_key, "workerId": None, "leaseUntil": None}
        self.tasks[task["id"]] = task
        return task, True

    def get(self, task_id):
        return self.tasks.get(task_id)

    def claim(self, task_id, worker_id, lease_until):
        task = self.tasks.get(task_id)
        if not task or task["status"] != "queued":
            return None
        now = datetime.now(timezone.utc)
        task.update({"status": "running", "workerId": worker_id, "startedAt": now, "leaseUntil": lease_until, "updatedAt": now})
        return task

    def update_running(self, task_id, worker_id, values):
        task = self.tasks.get(task_id)
        if not task or task["status"] != "running" or task["workerId"] != worker_id:
            return None
        task.update(values)
        task["updatedAt"] = datetime.now(timezone.utc)
        return task

    def update(self, task_id, values):
        task = self.tasks.get(task_id)
        if not task:
            return None
        task.update(values)
        task["updatedAt"] = datetime.now(timezone.utc)
        return task

    def cancel(self, task_id):
        task = self.tasks.get(task_id)
        if not task or task["status"] not in {"queued", "running"}:
            return None
        task.update({"status": "cancelled", "updatedAt": datetime.now(timezone.utc)})
        return task

    def expired_results(self, now):
        return [
            task
            for task in self.tasks.values()
            if task["status"] == "completed" and task.get("result", {}).get("expiresAt") <= now
        ]

    def expire(self, task_id, result=None):
        task = self.tasks.get(task_id)
        if task and task["status"] == "completed":
            task.update({"status": "expired", "updatedAt": datetime.now(timezone.utc)})
        return task


class ReportTaskLinksTest(unittest.TestCase):
    def setUp(self):
        self.storage = FakeReportTaskStorage()
        self.main_patchers = [
            patch.object(main, "report_task_storage", self.storage),
            patch.object(main, "publish_event", lambda topic, payload: None),
            patch.object(main, "Thread", ImmediateThread),
        ]
        for patcher in self.main_patchers:
            patcher.start()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.settings_patcher = patch.object(main.settings, "report_storage_dir", self.temp_dir.name)
        self.settings_patcher.start()

    def tearDown(self):
        self.settings_patcher.stop()
        for patcher in reversed(self.main_patchers):
            patcher.stop()
        self.temp_dir.cleanup()

    def assert_public_link(self, value):
        self.assertTrue(value.startswith("/v1/report-tasks/"), value)
        self.assertNotIn("/api/v1", value)
        self.assertNotIn("oms3", value)

    def create_orders_task(self):
        payload = main.ReportTaskCreate(reportType="orders", filter={}, format="xlsx")
        response = Response()
        body = main.start_report_generation(payload, response, None, {})
        return body, response

    def test_create_returns_public_location_and_status_url(self):
        body, response = self.create_orders_task()

        self.assert_public_link(response.headers["Location"])
        self.assert_public_link(body["statusUrl"])
        self.assertEqual(response.headers["Location"], body["statusUrl"])

    def test_status_response_uses_public_status_url(self):
        body, _ = self.create_orders_task()
        task = self.storage.get(body["taskId"])
        task["createdAt"] = datetime.now(timezone.utc) - timedelta(seconds=20)

        status = main.get_report_task_status(body["taskId"], Response(), {})

        self.assert_public_link(status["statusUrl"])
        self.assertEqual(status["status"], "completed")
        self.assert_public_link(status["result"]["downloadUrl"])

    def test_serialize_normalizes_legacy_backend_links(self):
        task = {
            "id": "tsk_legacy",
            "taskId": "tsk_legacy",
            "status": "completed",
            "progress": 100,
            "statusUrl": "/api/v1/report-tasks/tsk_legacy",
            "createdAt": datetime.now(timezone.utc),
            "updatedAt": datetime.now(timezone.utc),
            "parameters": {"reportType": "orders", "format": "xlsx", "filter": {}},
            "result": {
                "fileName": "orders.xlsx",
                "downloadUrl": "/api/v1/report-tasks/tsk_legacy/download",
                "expiresAt": datetime.now(timezone.utc) + timedelta(hours=1),
                "filePath": "/tmp/orders.xlsx",
            },
            "error": None,
        }

        serialized = main.serialize_task(task)

        self.assert_public_link(serialized["statusUrl"])
        self.assert_public_link(serialized["result"]["downloadUrl"])
        self.assertNotIn("filePath", serialized["result"])

    def test_legacy_report_route_returns_public_links(self):
        payload = main.ReportTaskCreate(reportType="orders", filter={}, format="xlsx")
        response = Response()

        body = main.request_report_legacy(payload, response, {})

        self.assert_public_link(response.headers["Location"])
        self.assert_public_link(body["statusUrl"])

    def test_idempotent_replay_returns_public_links_for_existing_task(self):
        first_body, _ = self.create_orders_task()
        payload = main.ReportTaskCreate(reportType="orders", filter={}, format="xlsx")
        response = Response()

        replay = main.start_report_generation(payload, response, "idem-1", {})
        replay_again = main.start_report_generation(payload, response, "idem-1", {})

        self.assertEqual(replay["taskId"], replay_again["taskId"])
        self.assert_public_link(replay_again["statusUrl"])
        self.assert_public_link(response.headers["Location"])

    def test_completed_shifts_report_returns_public_download_url(self):
        shifts = [
            {
                "id": "shift-1",
                "client_id": "client-1",
                "starts_at": "2026-10-05T09:00:00Z",
                "ends_at": "2026-10-05T18:00:00Z",
                "status": "A30_CHOICE",
                "location": "Moscow",
                "assigned_performer_id": None,
                "close_reason": None,
                "failure_reason": None,
                "created_at": "2026-10-01T12:00:00Z",
                "updated_at": "2026-10-05T12:00:00Z",
            }
        ]
        payload = main.ReportTaskCreate(
            reportType="shifts",
            filter={"startsAtFrom": "2026-10-01T00:00:00Z", "startsAtTo": "2026-10-31T23:59:59Z"},
            format="xlsx",
        )
        response = Response()

        with patch.object(main, "fetch_shifts_from_oms5", return_value=shifts):
            body = main.start_report_generation(payload, response, None, {})
        task = self.storage.get(body["taskId"])

        self.assertEqual(task["status"], "completed")
        self.assert_public_link(task["result"]["downloadUrl"])
        self.assert_public_link(body["statusUrl"])
        self.assertTrue(Path(task["result"]["filePath"]).exists())
        with ZipFile(task["result"]["filePath"]) as archive:
            self.assertIn("shift-1", archive.read("xl/worksheets/sheet1.xml").decode("utf-8"))

        download = main.download_report(task["id"], {})
        self.assertEqual(download.media_type, main.XLSX_CONTENT_TYPE)
        self.assertEqual(download.filename, task["result"]["fileName"])


if __name__ == "__main__":
    unittest.main()
