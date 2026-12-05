import unittest
from pathlib import Path

import yaml

SPEC_PATH = Path(__file__).resolve().parents[1] / "api" / "openapi.yaml"
METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
OPERATOR_ROLES = {"manager", "supervisor", "administrator"}


def load_spec() -> dict:
    with SPEC_PATH.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def operations(spec: dict):
    for path, path_item in spec["paths"].items():
        for method, operation in path_item.items():
            if method.lower() in METHODS:
                yield path, method.lower(), operation


def resolve_ref(spec: dict, ref: str):
    if not ref.startswith("#/"):
        raise AssertionError(f"external $ref: {ref}")
    value = spec
    for part in ref[2:].split("/"):
        value = value[part.replace("~1", "/").replace("~0", "~")]
    return value


def all_refs(value):
    if isinstance(value, dict):
        if isinstance(value.get("$ref"), str):
            yield value["$ref"]
        for child in value.values():
            yield from all_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from all_refs(child)


class OpenApiFragmentTest(unittest.TestCase):
    def setUp(self):
        self.spec = load_spec()

    def test_openapi_version_and_fragment_shape(self):
        self.assertEqual(self.spec["openapi"], "3.1.0")
        self.assertEqual(self.spec["info"]["title"], "OMS3 Reporting and Report Problem Events API")
        self.assertNotIn("servers", self.spec)

    def test_paths_are_public_and_ops_only(self):
        paths = set(self.spec["paths"])
        self.assertEqual(
            paths,
            {
                "/v1/report-tasks",
                "/v1/report-tasks/{taskId}",
                "/v1/report-tasks/{taskId}/download",
                "/v1/reports/problem-events",
                "/v1/reports/problem-events/{problemEventId}",
                "/v1/reports/problem-events/{problemEventId}/reprocess",
                "/v1/reports/problem-events/{problemEventId}/ignore",
                "/v1/reports/problem-events/{problemEventId}/manual-review",
                "/v1/reports/problem-events/{problemEventId}/dlq",
            },
        )
        for path in paths:
            self.assertNotIn("/api/v1", path)
            self.assertNotIn("/admin", path)
            self.assertNotIn("/v1/problem-events", path)

    def test_operation_ids_are_unique_and_oms3_prefixed(self):
        operation_ids = [operation["operationId"] for _, _, operation in operations(self.spec)]
        self.assertEqual(len(operation_ids), len(set(operation_ids)))
        self.assertEqual(len(operation_ids), 10)
        for operation_id in operation_ids:
            self.assertTrue(operation_id.startswith("oms3"), operation_id)

    def test_plane_and_family_metadata_matches_registry(self):
        for path, method, operation in operations(self.spec):
            if path.startswith("/v1/report-tasks"):
                self.assertEqual(operation["x-oms-owner"], "OMS3", (path, method))
                self.assertEqual(operation["x-oms-api-family"], "reporting", (path, method))
                self.assertEqual(operation["x-oms-plane"], "public", (path, method))
            else:
                self.assertTrue(path.startswith("/v1/reports/problem-events"), path)
                self.assertEqual(operation["x-oms-owner"], "OMS3", (path, method))
                self.assertEqual(operation["x-oms-api-family"], "report_problem_events", (path, method))
                self.assertEqual(operation["x-oms-plane"], "ops", (path, method))

    def test_all_operations_require_bearer_security(self):
        for path, method, operation in operations(self.spec):
            self.assertEqual(operation["security"], [{"bearerAuth": []}], (path, method))

    def test_ops_operations_require_operator_roles(self):
        for path, method, operation in operations(self.spec):
            if not path.startswith("/v1/reports/"):
                continue
            self.assertEqual(set(operation["x-oms-required-roles"]), OPERATOR_ROLES, (path, method))
        self.assertEqual(
            set(self.spec["components"]["securitySchemes"]["bearerAuth"]),
            {"type", "scheme", "bearerFormat", "description"},
        )

    def test_contract_has_no_development_header_mode(self):
        for path, method, operation in operations(self.spec):
            for parameter in operation.get("parameters", []):
                if "$ref" in parameter:
                    parameter = resolve_ref(self.spec, parameter["$ref"])
                self.assertNotEqual(parameter["name"].lower(), "x-operational-role", (path, method))

    def test_report_task_links_use_public_prefix(self):
        post = self.spec["paths"]["/v1/report-tasks"]["post"]
        accepted = post["responses"]["202"]["content"]["application/json"]["examples"]["accepted"]["value"]
        self.assertEqual(accepted["statusUrl"], "/v1/report-tasks/tsk_123")
        self.assertEqual(post["responses"]["202"]["headers"]["Location"]["schema"]["example"], "/v1/report-tasks/tsk_123")

        get = self.spec["paths"]["/v1/report-tasks/{taskId}"]["get"]
        completed = get["responses"]["200"]["content"]["application/json"]["examples"]["completed"]["value"]
        self.assertEqual(completed["statusUrl"], "/v1/report-tasks/tsk_123")
        self.assertEqual(completed["result"]["downloadUrl"], "/v1/report-tasks/tsk_123/download")

        schemas = self.spec["components"]["schemas"]
        self.assertEqual(schemas["ReportTaskAccepted"]["properties"]["statusUrl"]["pattern"], "^/v1/report-tasks/")
        self.assertEqual(schemas["ReportResult"]["properties"]["downloadUrl"]["pattern"], "^/v1/report-tasks/")

    def test_problem_event_filters_and_cursor_are_preserved(self):
        operation = self.spec["paths"]["/v1/reports/problem-events"]["get"]
        names = {parameter.get("name") or resolve_ref(self.spec, parameter["$ref"])["name"] for parameter in operation["parameters"]}
        self.assertEqual(
            names,
            {"status", "error_code", "error_type", "shift_id", "event_type", "updated_since", "limit", "cursor"},
        )
        self.assertIn("X-Next-Cursor", operation["responses"]["200"]["headers"])
        items = operation["responses"]["200"]["content"]["application/json"]["schema"]["items"]
        self.assertEqual(items["$ref"], "#/components/schemas/ProblemEventSummary")

    def test_action_bodies_and_responses_are_declared(self):
        schemas = self.spec["components"]["schemas"]
        self.assertEqual(schemas["ManualProblemEventAction"]["required"], ["comment"])
        for action in ("reprocess", "ignore", "manual-review", "dlq"):
            operation = self.spec["paths"][f"/v1/reports/problem-events/{{problemEventId}}/{action}"]["post"]
            request_body = resolve_ref(self.spec, operation["requestBody"]["$ref"])
            self.assertTrue(request_body["required"])
            self.assertEqual(
                request_body["content"]["application/json"]["schema"]["$ref"],
                "#/components/schemas/ManualProblemEventAction",
            )
            response_schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
            self.assertEqual(response_schema["$ref"], "#/components/schemas/ProblemEventSummary")

    def test_required_schemas_exist(self):
        schemas = self.spec["components"]["schemas"]
        for name in (
            "ReportTaskCreate",
            "ReportTaskAccepted",
            "ReportTask",
            "ReportResult",
            "ReportError",
            "ReportDownload",
            "ProblemEventStatus",
            "ProblemEventErrorType",
            "ProblemEventSummary",
            "ProblemEvent",
            "ManualProblemEventAction",
        ):
            self.assertIn(name, schemas)

    def test_all_refs_are_local_and_resolve(self):
        for ref in all_refs(self.spec):
            resolve_ref(self.spec, ref)

    def test_problem_event_detail_extends_summary(self):
        detail = self.spec["components"]["schemas"]["ProblemEvent"]
        self.assertEqual(detail["allOf"][0], {"$ref": "#/components/schemas/ProblemEventSummary"})
        self.assertEqual(set(detail["allOf"][1]["required"]), {"payload", "manual_actions"})


if __name__ == "__main__":
    unittest.main()
