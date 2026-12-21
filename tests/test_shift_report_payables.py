import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from fastapi import Response

from app import main


EXPECTED_COLUMNS = [
    ("shift_id", "id"),
    ("client_id", "client_id"),
    ("starts_at", "starts_at"),
    ("ends_at", "ends_at"),
    ("status", "status"),
    ("location", "location"),
    ("assigned_performer_id", "assigned_performer_id"),
    ("close_reason", "close_reason"),
    ("failure_reason", "failure_reason"),
    ("created_at", "created_at"),
    ("updated_at", "updated_at"),
    ("assigned_person_id", "assigned_person_id"),
    ("assigned_display_name", "assigned_display_name"),
    ("payable_id", "payable_id"),
    ("payable_amount", "payable_amount"),
    ("payable_currency", "payable_currency"),
    ("payable_status", "payable_status"),
    ("payable_reason", "payable_reason"),
]
NEW_COLUMN_HEADERS = [header for header, _ in EXPECTED_COLUMNS[11:]]
SHEET_NAMESPACE = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


class ImmediateThread:
    def __init__(self, target, args=(), daemon=None):
        self.target = target
        self.args = args

    def start(self):
        self.target(*self.args)


class FakeReportTaskStorage:
    def __init__(self):
        self.tasks = {}

    def create_or_get(self, task, idempotency_key):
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

    def expired_results(self, now):
        return []


def shift(**overrides):
    values = {
        "id": "shift-base",
        "client_id": "client-1",
        "starts_at": "2026-10-05T09:00:00Z",
        "ends_at": "2026-10-05T18:00:00Z",
        "status": "completed",
        "location": "Moscow",
        "assigned_performer_id": None,
        "close_reason": "completed",
        "failure_reason": None,
        "created_at": "2026-10-01T12:00:00Z",
        "updated_at": "2026-10-05T18:05:00Z",
    }
    values.update(overrides)
    return values


def read_sheet_rows(file_path: Path) -> list[list[str]]:
    with ZipFile(file_path) as archive:
        sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    rows = []
    for row in sheet.findall(".//main:sheetData/main:row", SHEET_NAMESPACE):
        values = []
        for cell in row.findall("main:c", SHEET_NAMESPACE):
            text = cell.find("main:is/main:t", SHEET_NAMESPACE)
            values.append("" if text is None or text.text is None else text.text)
        rows.append(values)
    return rows


class ShiftReportPayablesTest(unittest.TestCase):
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

    def build_report(self, shifts):
        payload = main.ReportTaskCreate(
            reportType="shifts",
            filter={"startsAtFrom": "2026-10-01T00:00:00Z", "startsAtTo": "2026-10-31T23:59:59Z"},
            format="xlsx",
        )
        with patch.object(main, "fetch_shifts_from_oms5", return_value=shifts) as fetch:
            body = main.start_report_generation(payload, Response(), None, {})
        task = self.storage.get(body["taskId"])
        return task, fetch

    def test_shift_report_columns_keep_existing_order_and_append_payables(self):
        self.assertEqual(main.SHIFT_REPORT_COLUMNS, EXPECTED_COLUMNS)

    def test_shifts_report_includes_performer_and_payables_rows(self):
        shifts = [
            shift(
                id="shift-missing-timesheet",
                assigned_performer_id="performer-1",
                close_reason="failed",
                failure_reason="client_timesheet_missing",
                assigned_person_id="person-1",
                assigned_display_name="Иванов Иван Иванович",
                payable_id="payable-1",
                payable_amount="12500.50",
                payable_currency="RUB",
                payable_status="owed",
                payable_reason="client_timesheet_missing",
            ),
            shift(
                id="shift-normal-paid",
                assigned_performer_id="performer-2",
                assigned_person_id="person-2",
                assigned_display_name="Петров Петр Петрович",
                payable_id="payable-2",
                payable_amount="8000",
                payable_currency="RUB",
                payable_status="paid",
                payable_reason="timesheet_approved",
            ),
            shift(
                id="shift-normal-owed",
                assigned_performer_id="performer-3",
                assigned_person_id="person-3",
                assigned_display_name="Сидоров Иван Сергеевич",
                payable_id="payable-3",
                payable_amount="9100.00",
                payable_currency="RUB",
                payable_status="owed",
                payable_reason="timesheet_approved",
            ),
            shift(
                id="shift-cancelled",
                status="cancelled",
                assigned_performer_id="performer-4",
                close_reason="cancelled",
                assigned_person_id="person-4",
                assigned_display_name="Смирнов Алексей Иванович",
                payable_id="payable-4",
                payable_amount="5000.00",
                payable_currency="RUB",
                payable_status="cancelled",
                payable_reason="shift_cancelled",
            ),
            shift(
                id="shift-client-rejected",
                assigned_performer_id="performer-5",
                close_reason="failed",
                failure_reason="client_rejected",
                assigned_person_id="person-5",
                assigned_display_name="Кузнецов Дмитрий Викторович",
                payable_id="payable-5",
                payable_amount="6500.00",
                payable_currency="RUB",
                payable_status="cancelled",
                payable_reason="shift_completed",
            ),
            shift(
                id="shift-timesheet-invalid",
                assigned_performer_id="performer-6",
                close_reason="failed",
                failure_reason="timesheet_invalid",
                assigned_person_id="person-6",
                assigned_display_name="Попова Елена Игоревна",
            ),
            shift(
                id="shift-without-payable",
                status="A30_CHOICE",
                assigned_performer_id=None,
                close_reason=None,
                failure_reason=None,
            ),
            shift(
                id="shift-legacy-response",
                status="A30_CHOICE",
                assigned_performer_id="performer-legacy",
            ),
        ]

        task, fetch = self.build_report(shifts)

        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["progress"], 100)
        self.assertEqual(Path(task["result"]["fileName"]).suffix, ".xlsx")
        self.assertTrue(task["result"]["fileName"].startswith(f"shifts-{task['id']}-20261001-20261031"))
        self.assertEqual(task["result"]["expiresAt"] - task["completedAt"], timedelta(days=30))
        fetch.assert_called_once_with(
            datetime(2026, 10, 1, 0, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 10, 31, 23, 59, 59, tzinfo=timezone.utc),
        )
        file_path = Path(task["result"]["filePath"])
        self.assertTrue(file_path.exists())

        rows = read_sheet_rows(file_path)
        self.assertEqual(rows[0], [header for header, _ in EXPECTED_COLUMNS])
        self.assertEqual(len(rows), len(shifts) + 1)
        by_shift_id = {row[0]: row for row in rows[1:]}
        self.assertEqual(list(by_shift_id), [item["id"] for item in shifts])
        self.assertTrue(all(len(row) == len(EXPECTED_COLUMNS) for row in rows))

        missing_timesheet = dict(zip([header for header, _ in EXPECTED_COLUMNS], by_shift_id["shift-missing-timesheet"]))
        self.assertEqual(missing_timesheet["assigned_performer_id"], "performer-1")
        self.assertEqual(missing_timesheet["close_reason"], "failed")
        self.assertEqual(missing_timesheet["failure_reason"], "client_timesheet_missing")
        self.assertEqual(missing_timesheet["assigned_person_id"], "person-1")
        self.assertEqual(missing_timesheet["assigned_display_name"], "Иванов Иван Иванович")
        self.assertEqual(missing_timesheet["payable_id"], "payable-1")
        self.assertEqual(missing_timesheet["payable_amount"], "12500.50")
        self.assertEqual(missing_timesheet["payable_currency"], "RUB")
        self.assertEqual(missing_timesheet["payable_status"], "owed")
        self.assertEqual(missing_timesheet["payable_reason"], "client_timesheet_missing")

        paid = dict(zip([header for header, _ in EXPECTED_COLUMNS], by_shift_id["shift-normal-paid"]))
        self.assertEqual(paid["payable_amount"], "8000")
        self.assertEqual(paid["payable_currency"], "RUB")
        self.assertEqual(paid["payable_status"], "paid")

        owed = dict(zip([header for header, _ in EXPECTED_COLUMNS], by_shift_id["shift-normal-owed"]))
        self.assertEqual(owed["assigned_display_name"], "Сидоров Иван Сергеевич")
        self.assertEqual(owed["payable_amount"], "9100.00")
        self.assertEqual(owed["payable_status"], "owed")

        cancelled = dict(zip([header for header, _ in EXPECTED_COLUMNS], by_shift_id["shift-cancelled"]))
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["payable_status"], "cancelled")
        self.assertEqual(cancelled["payable_amount"], "5000.00")

        client_rejected = dict(zip([header for header, _ in EXPECTED_COLUMNS], by_shift_id["shift-client-rejected"]))
        self.assertEqual(client_rejected["failure_reason"], "client_rejected")
        self.assertEqual(client_rejected["assigned_performer_id"], "performer-5")
        self.assertEqual(client_rejected["assigned_person_id"], "person-5")
        self.assertEqual(client_rejected["assigned_display_name"], "Кузнецов Дмитрий Викторович")
        self.assertEqual(client_rejected["payable_id"], "payable-5")
        self.assertEqual(client_rejected["payable_amount"], "6500.00")
        self.assertEqual(client_rejected["payable_currency"], "RUB")
        self.assertEqual(client_rejected["payable_status"], "cancelled")
        self.assertEqual(client_rejected["payable_reason"], "shift_completed")

        timesheet_invalid = dict(zip([header for header, _ in EXPECTED_COLUMNS], by_shift_id["shift-timesheet-invalid"]))
        self.assertEqual(timesheet_invalid["failure_reason"], "timesheet_invalid")
        self.assertEqual(timesheet_invalid["assigned_performer_id"], "performer-6")
        self.assertEqual(timesheet_invalid["assigned_person_id"], "person-6")
        self.assertEqual(timesheet_invalid["assigned_display_name"], "Попова Елена Игоревна")
        for header in ("payable_id", "payable_amount", "payable_currency", "payable_status", "payable_reason"):
            self.assertEqual(timesheet_invalid[header], "")

        for shift_id in ("shift-without-payable", "shift-legacy-response"):
            with self.subTest(shift_id=shift_id):
                row = dict(zip([header for header, _ in EXPECTED_COLUMNS], by_shift_id[shift_id]))
                self.assertEqual(row["shift_id"], shift_id)
                for header in NEW_COLUMN_HEADERS:
                    self.assertEqual(row[header], "")

        legacy = dict(zip([header for header, _ in EXPECTED_COLUMNS], by_shift_id["shift-legacy-response"]))
        self.assertEqual(legacy["assigned_performer_id"], "performer-legacy")

        download = main.download_report(task["id"], {})
        self.assertEqual(download.media_type, main.XLSX_CONTENT_TYPE)
        self.assertEqual(download.filename, task["result"]["fileName"])


if __name__ == "__main__":
    unittest.main()
