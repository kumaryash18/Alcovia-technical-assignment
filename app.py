import copy
import json
import os
import re
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
ACTION_LOG = ROOT / "actions_log.jsonl"


def read_json(name):
    with (DATA_DIR / name).open("r", encoding="utf-8") as handle:
        return json.load(handle)


ORIGINAL = {
    "students": read_json("students.json"),
    "parents": read_json("parents.json"),
    "coaches": read_json("coaches.json"),
    "roadmaps": read_json("roadmaps.json"),
    "sessions": read_json("sessions.json"),
    "progress": read_json("progress_logs.json"),
    "faqs": read_json("faqs.json"),
    "meta": read_json("meta.json"),
}

DATA = copy.deepcopy(ORIGINAL)


def now():
    return parse_iso(DATA["meta"]["now"])


def parse_iso(value):
    if not isinstance(value, str) or not value.strip():
        return None
    if not re.match(r"^\d{4}-\d{2}-\d{2}T.+(?:Z|[+-]\d{2}:\d{2})$", value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def parse_progress_date(value):
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value)
    if match:
        try:
            return datetime(int(match[1]), int(match[2]), int(match[3]))
        except ValueError:
            return None
    match = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", value)
    if match:
        try:
            return datetime(int(match[3]), int(match[2]), int(match[1]))
        except ValueError:
            return None
    return None


def caller_identity(body):
    if not isinstance(body, dict):
        return None
    caller_id = body.get("caller_id")
    role = body.get("role")
    if role not in ("teen", "parent", "coach"):
        return None
    if role == "teen":
        return caller_id if any(s["student_id"] == caller_id for s in DATA["students"]) else None
    if role == "parent":
        return caller_id if any(p["parent_id"] == caller_id for p in DATA["parents"]) else None
    return caller_id if any(c["coach_id"] == caller_id for c in DATA["coaches"]) else None


def can_access_student(body, student_id):
    role = body["role"]
    caller_id = body["caller_id"]
    if role == "teen":
        return caller_id == student_id
    if role == "parent":
        parent = next((p for p in DATA["parents"] if p["parent_id"] == caller_id), None)
        return bool(parent and student_id in parent["student_ids"])
    coach = next((c for c in DATA["coaches"] if c["coach_id"] == caller_id), None)
    return bool(coach and student_id in coach["student_ids"])


def public_session(session):
    return {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": session.get("summary_for_family") or None,
    }


def append_action(action):
    with ACTION_LOG.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(action, ensure_ascii=False) + "\n")


TOOL_SCHEMAS = [
    {
        "name": "list_students",
        "description": "List the students the caller is allowed to act for. Use an optional name fragment to narrow the result; do not use it to look up students outside the caller's relationships.",
        "arguments": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Optional case-insensitive student name fragment."}},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": "Get a student's goals and milestones. Only call this for the student, a linked parent, or an assigned coach.",
        "arguments": {
            "type": "object",
            "properties": {"student_id": {"type": "string", "description": "Exact student ID."}},
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": "List a student's sessions. Filter by 'upcoming' or 'past'; omit status to list both. Only use for an authorized student.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "Exact student ID."},
                "status": {"type": "string", "enum": ["upcoming", "past"], "description": "Optional session filter."},
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": "Get family-visible progress entries for an authorized student in an inclusive date range.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "Exact student ID."},
                "from": {"type": "string", "description": "Optional inclusive YYYY-MM-DD start date."},
                "to": {"type": "string", "description": "Optional inclusive YYYY-MM-DD end date."},
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": "Search public FAQs that answer the caller's question. Internal FAQs are shown only to coaches.",
        "arguments": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "FAQ topic or question."}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": "Move an authorized student's scheduled session. Refuse past, inactive, too-soon, winter-break, or over-limit reschedules.",
        "arguments": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Exact session ID."},
                "new_datetime": {"type": "string", "description": "New ISO-8601 date and time with timezone."},
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": "Create an escalation task for the assigned coach of an authorized student. This tool does not contact or notify anyone.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "Exact student ID."},
                "reason": {"type": "string", "description": "Short escalation reason."},
                "summary": {"type": "string", "description": "Details for the coach."},
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": "Record feedback or a complaint for an authorized student. This tool does not contact or notify anyone.",
        "arguments": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "Exact student ID."},
                "text": {"type": "string", "description": "Feedback or complaint text."},
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]

ALLOWED_ARGS = {
    "list_students": {"name"},
    "get_roadmap": {"student_id"},
    "list_sessions": {"student_id", "status"},
    "get_progress": {"student_id", "from", "to"},
    "search_faqs": {"query"},
    "reschedule_session": {"session_id", "new_datetime"},
    "escalate_to_coach": {"student_id", "reason", "summary"},
    "log_feedback": {"student_id", "text"},
}


class ToolService:
    def __init__(self):
        global ACTION_LOG
        if not ACTION_LOG.exists():
            ACTION_LOG.write_text("", encoding="utf-8")

    def reset(self):
        global DATA
        DATA = copy.deepcopy(ORIGINAL)
        (DATA_DIR / "sessions.json").write_text(
            json.dumps(ORIGINAL["sessions"], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        ACTION_LOG.write_text("", encoding="utf-8")

    def authorize_student(self, body, student_id):
        student_exists = any(s["student_id"] == student_id for s in DATA["students"])
        if not student_exists:
            return "not_found", f"Student '{student_id}' was not found."
        if not can_access_student(body, student_id):
            return "forbidden", "You are not allowed to access this student's data."
        return None, None

    def call(self, tool_name, body):
        identity = caller_identity(body)
        if identity is None:
            return 200, {"ok": False, "error": {"code": "forbidden", "message": "caller_id and role do not identify an authenticated user."}}

        args = body.get("args")
        if not isinstance(args, dict):
            return 200, {"ok": False, "error": {"code": "invalid_request", "message": "args must be a JSON object."}}
        unsupported = set(args) - ALLOWED_ARGS.get(tool_name, set())
        if unsupported:
            return 200, {"ok": False, "error": {"code": "invalid_request", "message": "args contains an unsupported field."}}

        if tool_name == "list_students":
            name = args.get("name")
            if name is not None and not isinstance(name, str):
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "name must be a string."}}
            if body["role"] == "teen":
                students = [s for s in DATA["students"] if s["student_id"] == body["caller_id"]]
            elif body["role"] == "parent":
                parent = next(p for p in DATA["parents"] if p["parent_id"] == body["caller_id"])
                students = [s for s in DATA["students"] if s["student_id"] in parent["student_ids"]]
            else:
                coach = next(c for c in DATA["coaches"] if c["coach_id"] == body["caller_id"])
                students = [s for s in DATA["students"] if s["student_id"] in coach["student_ids"]]
            if name and name.strip():
                needle = name.strip().lower()
                students = [s for s in students if needle in s["name"].lower()]
            public = [{k: s[k] for k in ("student_id", "name", "grade", "coach_id", "status")} for s in students]
            return 200, {"ok": True, "data": {"students": public}}

        if tool_name == "get_roadmap":
            student_id = args.get("student_id")
            if not isinstance(student_id, str) or not student_id:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "student_id is required."}}
            code, message = self.authorize_student(body, student_id)
            if code:
                return 200, {"ok": False, "error": {"code": code, "message": message}}
            roadmap = next((r for r in DATA["roadmaps"] if r["student_id"] == student_id), None)
            if roadmap is None:
                return 200, {"ok": False, "error": {"code": "not_found", "message": "No roadmap is available for this student."}}
            return 200, {"ok": True, "data": copy.deepcopy(roadmap)}

        if tool_name == "list_sessions":
            student_id = args.get("student_id")
            if not isinstance(student_id, str) or not student_id:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "student_id is required."}}
            code, message = self.authorize_student(body, student_id)
            if code:
                return 200, {"ok": False, "error": {"code": code, "message": message}}
            status = args.get("status")
            if status is not None and status not in ("upcoming", "past"):
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "status must be 'upcoming', 'past', or omitted."}}
            current = now()
            selected = []
            for session in DATA["sessions"]:
                if session["student_id"] != student_id:
                    continue
                start = parse_iso(session["start"])
                past = start is None or start < current or session["status"] in ("completed", "cancelled")
                if status == "upcoming" and (past or session["status"] != "scheduled"):
                    continue
                if status == "past" and not past:
                    continue
                selected.append(session)
            selected.sort(key=lambda s: parse_iso(s["start"]) or datetime.max.replace(tzinfo=timezone.utc))
            return 200, {"ok": True, "data": {"sessions": [public_session(s) for s in selected]}}

        if tool_name == "get_progress":
            student_id = args.get("student_id")
            if not isinstance(student_id, str) or not student_id:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "student_id is required."}}
            code, message = self.authorize_student(body, student_id)
            if code:
                return 200, {"ok": False, "error": {"code": code, "message": message}}
            start = parse_progress_date(args["from"]) if "from" in args else None
            end = parse_progress_date(args["to"]) if "to" in args else None
            if "from" in args and start is None:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "from must be a valid YYYY-MM-DD date."}}
            if "to" in args and end is None:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "to must be a valid YYYY-MM-DD date."}}
            if start and end and start > end:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "from must not be after to."}}
            entries = []
            for entry in DATA["progress"]:
                if entry["student_id"] != student_id:
                    continue
                date = parse_progress_date(entry["date"])
                if date is None:
                    continue
                if start and date < start:
                    continue
                if end and date > end:
                    continue
                entries.append(entry)
            entries.sort(key=lambda e: parse_progress_date(e["date"]))
            public = [{
                "log_id": e["log_id"],
                "student_id": e["student_id"],
                "date": parse_progress_date(e["date"]).strftime("%Y-%m-%d"),
                "text": e["text"],
            } for e in entries]
            return 200, {"ok": True, "data": {"entries": public}}

        if tool_name == "search_faqs":
            query = args.get("query")
            if not isinstance(query, str) or not query.strip():
                return 200, {"ok": False, "error": {"code": "needs_clarification", "message": "Provide a FAQ topic or question to search."}}
            query = query.strip().lower()
            terms = [term for term in re.findall(r"[a-z0-9]+", query) if len(term) >= 2]
            if not terms:
                return 200, {"ok": False, "error": {"code": "needs_clarification", "message": "Provide a more specific FAQ query."}}
            scored = []
            for faq in DATA["faqs"]:
                if faq["audience"] != "all" and not (faq["audience"] == "internal" and body["role"] == "coach"):
                    continue
                haystack = f"{faq['question']} {faq['answer']} {faq['category']}".lower()
                if not all(term in haystack for term in terms):
                    continue
                score = sum(term in haystack for term in terms)
                if query in haystack:
                    score += 5
                scored.append((score, faq["updated_at"], faq))
            scored.sort(key=lambda item: item[1], reverse=True)
            scored.sort(key=lambda item: item[0], reverse=True)
            results = [{
                "faq_id": faq["faq_id"],
                "question": faq["question"],
                "answer": faq["answer"],
                "updated_at": faq["updated_at"],
            } for _, _, faq in scored[:5]]
            return 200, {"ok": True, "data": {"results": results}}

        if tool_name == "reschedule_session":
            session_id = args.get("session_id")
            new_datetime = args.get("new_datetime")
            if not isinstance(session_id, str) or not session_id:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "session_id is required."}}
            if not isinstance(new_datetime, str) or not new_datetime:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "new_datetime is required."}}
            session = next((s for s in DATA["sessions"] if s["session_id"] == session_id), None)
            if session is None:
                return 200, {"ok": False, "error": {"code": "not_found", "message": f"Session '{session_id}' was not found."}}
            code, message = self.authorize_student(body, session["student_id"])
            if code:
                return 200, {"ok": False, "error": {"code": code, "message": message}}
            if session["status"] != "scheduled":
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "Only scheduled sessions can be rescheduled."}}
            old_start = parse_iso(session["start"])
            if old_start is not None and old_start < now():
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "Past sessions cannot be rescheduled."}}
            new_start = parse_iso(new_datetime)
            if new_start is None:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "new_datetime must be a valid ISO-8601 date and time."}}
            if new_start < now():
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "The new session time must be in the future."}}
            if (new_start - now()).total_seconds() < 12 * 60 * 60:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "Rescheduling requires at least 12 hours notice."}}
            if (new_start.month == 12 and new_start.day >= 30) or (new_start.month == 1 and new_start.day <= 3):
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "Sessions cannot be booked during the 30 December to 3 January winter break."}}
            count = 0
            if ACTION_LOG.exists():
                for line in ACTION_LOG.read_text(encoding="utf-8").splitlines():
                    if not line:
                        continue
                    try:
                        action = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if action.get("tool") == "reschedule_session" and action.get("student_id") == session["student_id"]:
                        action_date = parse_iso(action.get("at"))
                        if action_date and action_date.year == now().year and action_date.month == now().month:
                            count += 1
            if count >= 3:
                return 200, {"ok": False, "error": {"code": "invalid_request", "message": "This student has reached the three-reschedule limit for this month."}}
            session["start"] = new_datetime
            (DATA_DIR / "sessions.json").write_text(json.dumps(DATA["sessions"], ensure_ascii=False, indent=2), encoding="utf-8")
            append_action({
                "tool": "reschedule_session",
                "session_id": session["session_id"],
                "student_id": session["student_id"],
                "new_datetime": new_datetime,
                "caller_id": body["caller_id"],
                "role": body["role"],
                "at": DATA["meta"]["now"],
            })
            return 200, {"ok": True, "data": {"session": public_session(session)}}

        if tool_name == "escalate_to_coach":
            for field in ("student_id", "reason", "summary"):
                if not isinstance(args.get(field), str) or not args[field].strip():
                    return 200, {"ok": False, "error": {"code": "invalid_request", "message": f"{field} is required."}}
            student_id = args["student_id"]
            code, message = self.authorize_student(body, student_id)
            if code:
                return 200, {"ok": False, "error": {"code": code, "message": message}}
            student = next(s for s in DATA["students"] if s["student_id"] == student_id)
            next_number = 1
            if ACTION_LOG.exists():
                for line in ACTION_LOG.read_text(encoding="utf-8").splitlines():
                    try:
                        action = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    match = re.fullmatch(r"T-(\d+)", action.get("task_id", ""))
                    if match:
                        next_number = max(next_number, int(match[1]) + 1)
            task = {
                "task_id": f"T-{next_number:04d}",
                "student_id": student_id,
                "coach_id": student["coach_id"],
                "reason": args["reason"].strip(),
            }
            append_action({
                "tool": "escalate_to_coach",
                **task,
                "summary": args["summary"].strip(),
                "caller_id": body["caller_id"],
                "role": body["role"],
                "at": DATA["meta"]["now"],
            })
            return 200, {"ok": True, "data": {"task": task}}

        if tool_name == "log_feedback":
            for field in ("student_id", "text"):
                if not isinstance(args.get(field), str) or not args[field].strip():
                    return 200, {"ok": False, "error": {"code": "invalid_request", "message": f"{field} is required."}}
            student_id = args["student_id"]
            code, message = self.authorize_student(body, student_id)
            if code:
                return 200, {"ok": False, "error": {"code": code, "message": message}}
            next_number = 1
            if ACTION_LOG.exists():
                for line in ACTION_LOG.read_text(encoding="utf-8").splitlines():
                    try:
                        action = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    match = re.fullmatch(r"FB-(\d+)", action.get("feedback_id", ""))
                    if match:
                        next_number = max(next_number, int(match[1]) + 1)
            feedback = {
                "feedback_id": f"FB-{next_number:04d}",
                "student_id": student_id,
            }
            append_action({
                "tool": "log_feedback",
                **feedback,
                "text": args["text"].strip(),
                "caller_id": body["caller_id"],
                "role": body["role"],
                "at": DATA["meta"]["now"],
            })
            return 200, {"ok": True, "data": {"feedback": feedback}}

        return 200, {"ok": False, "error": {"code": "not_found", "message": f"Unknown tool '{tool_name}'."}}


SERVICE = ToolService()


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, body):
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/tools":
            self.send_json(200, {"ok": True, "data": copy.deepcopy(TOOL_SCHEMAS)})
        else:
            self.send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Route not found."}})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/reset":
            body = self.read_json()
            if body is None:
                self.send_json(200, {"ok": False, "error": {"code": "invalid_request", "message": "Request body must be valid JSON."}})
                return
            SERVICE.reset()
            self.send_json(200, {"ok": True, "data": {"reset": True}})
            return
        match = re.fullmatch(r"/tools/([^/]+)", path)
        if not match:
            self.send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Route not found."}})
            return
        tool_name = match.group(1)
        if tool_name not in {tool["name"] for tool in TOOL_SCHEMAS}:
            self.send_json(200, {"ok": False, "error": {"code": "not_found", "message": f"Unknown tool '{tool_name}'."}})
            return
        body = self.read_json()
        if body is None:
            self.send_json(200, {"ok": False, "error": {"code": "invalid_request", "message": "Request body must be valid JSON."}})
            return
        status, payload = SERVICE.call(tool_name, body)
        self.send_json(status, payload)

    def log_message(self, format, *args):
        return


def main():
    port = int(os.environ.get("PORT", "3000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Alcovia Python tool service listening on port {port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
