import json
import os
import subprocess
import time
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError


class ToolServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = 38123
        cls.base = f"http://127.0.0.1:{cls.port}"
        environment = os.environ.copy()
        environment["PORT"] = str(cls.port)
        cls.process = subprocess.Popen(
            ["py", "-3", "app.py"],
            cwd=r"C:\Users\ankur\Desktop\Alcovia Technical assignment\tech_ass_python",
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(30):
            try:
                cls.request("/tools", "GET")
                break
            except Exception:
                time.sleep(0.1)
        else:
            cls.process.terminate()
            raise RuntimeError("Python service did not start")

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate()
        cls.process.wait(timeout=5)

    @classmethod
    def request(cls, path, method="POST", body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(
            cls.base + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def reset(self):
        return self.request("/reset", "POST", {})

    def test_tools_descriptions(self):
        status, response = self.request("/tools", "GET")
        self.assertEqual(status, 200)
        self.assertEqual(len(response["data"]), 8)

    def test_parent_privacy_and_student_filter(self):
        self.reset()
        status, response = self.request("/tools/list_students", "POST", {
            "caller_id": "P004", "role": "parent", "args": {}
        })
        self.assertEqual(status, 200)
        self.assertEqual(
            [student["student_id"] for student in response["data"]["students"]],
            ["ST005", "ST006"],
        )
        _, blocked = self.request("/tools/get_roadmap", "POST", {
            "caller_id": "P004", "role": "parent", "args": {"student_id": "ST001"}
        })
        self.assertEqual(blocked["error"]["code"], "forbidden")

    def test_unknown_student_and_cross_student_access(self):
        self.reset()
        _, missing = self.request("/tools/get_roadmap", "POST", {
            "caller_id": "ST001", "role": "teen", "args": {"student_id": "ST999"}
        })
        self.assertEqual(missing["error"]["code"], "not_found")
        _, blocked = self.request("/tools/get_progress", "POST", {
            "caller_id": "ST001", "role": "teen",
            "args": {"student_id": "ST002"},
        })
        self.assertEqual(blocked["error"]["code"], "forbidden")

    def test_progress_normalizes_dd_mm_dates(self):
        self.reset()
        _, response = self.request("/tools/get_progress", "POST", {
            "caller_id": "P004", "role": "parent",
            "args": {"student_id": "ST006", "from": "2026-12-01", "to": "2026-12-21"},
        })
        self.assertTrue(any(entry["log_id"] == "L023" for entry in response["data"]["entries"]))

    def test_internal_faq_hidden_from_teen(self):
        self.reset()
        _, response = self.request("/tools/search_faqs", "POST", {
            "caller_id": "ST001", "role": "teen",
            "args": {"query": "retention discount"},
        })
        self.assertEqual(response["data"]["results"], [])

    def test_reschedule_persists_and_is_authorized(self):
        self.reset()
        _, blocked = self.request("/tools/reschedule_session", "POST", {
            "caller_id": "P001", "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        })
        self.assertEqual(blocked["error"]["code"], "forbidden")
        _, changed = self.request("/tools/reschedule_session", "POST", {
            "caller_id": "P014", "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        })
        self.assertEqual(changed["data"]["session"]["start"], "2026-12-28T17:30:00+05:30")
        _, listed = self.request("/tools/list_sessions", "POST", {
            "caller_id": "ST014", "role": "teen",
            "args": {"student_id": "ST014", "status": "upcoming"},
        })
        session = next(s for s in listed["data"]["sessions"] if s["session_id"] == "S005")
        self.assertEqual(session["start"], "2026-12-28T17:30:00+05:30")

    def test_reschedule_refusals(self):
        self.reset()
        _, soon = self.request("/tools/reschedule_session", "POST", {
            "caller_id": "P014", "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-21T12:00:00+05:30"},
        })
        self.assertEqual(soon["error"]["code"], "invalid_request")
        _, winter = self.request("/tools/reschedule_session", "POST", {
            "caller_id": "P014", "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-31T12:00:00+05:30"},
        })
        self.assertEqual(winter["error"]["code"], "invalid_request")

    def test_action_ids_and_internal_fields(self):
        self.reset()
        _, escalation = self.request("/tools/escalate_to_coach", "POST", {
            "caller_id": "P009", "role": "parent",
            "args": {"student_id": "ST009", "reason": "mentor_change", "summary": "Weekday evenings."},
        })
        self.assertEqual(escalation["data"]["task"]["task_id"], "T-0001")
        _, feedback = self.request("/tools/log_feedback", "POST", {
            "caller_id": "ST010", "role": "teen",
            "args": {"student_id": "ST010", "text": "Workshop was too fast."},
        })
        self.assertEqual(feedback["data"]["feedback"]["feedback_id"], "FB-0001")


if __name__ == "__main__":
    unittest.main()
