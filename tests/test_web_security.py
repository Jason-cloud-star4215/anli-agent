"""Web 路由安全回归测试：全接口 task_id 校验与 POST 请求体大小限制。"""

from __future__ import annotations

import io
import json
import unittest

from anli.web import Handler, MAX_REQUEST_BODY_BYTES


class _FakeHandler(Handler):
    """脱离真实 socket 构造 Handler，用于零开销验证路由入口校验。"""

    def __init__(self, path: str, body: bytes = b"{}", content_length: str | None = None):
        self.path = path
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.headers = {
            "Content-Length": (
                str(len(body)) if content_length is None else content_length
            )
        }
        self.status_code: int | None = None
        self.response_headers: dict[str, str] = {}

    def send_response(self, code: int, message: str | None = None) -> None:
        self.status_code = code

    def send_header(self, keyword: str, value: str) -> None:
        self.response_headers[keyword] = value

    def end_headers(self) -> None:
        return None

    def json_payload(self) -> dict:
        return json.loads(self.wfile.getvalue().decode("utf-8"))


class WebSecurityTest(unittest.TestCase):
    BAD_TASK_IDS = ["../secret", "..", "a/b", "task with space", "x" * 45, ""]

    def test_invalid_task_id_rejected_across_all_endpoints(self):
        for bad_id in self.BAD_TASK_IDS:
            for label, fn in (
                ("task", lambda tid: self._call_handler("GET", f"/api/tasks/{tid}", "_task", tid)),
                ("stream", lambda tid: self._call_handler("GET", f"/api/tasks/{tid}/stream", "_stream", tid)),
                ("export", lambda tid: self._call_handler("GET", f"/api/tasks/{tid}/export?format=md", "_export", tid)),
                ("approve", lambda tid: self._call_handler("POST", f"/api/tasks/{tid}/approve", "_approve", tid)),
                ("evidence", lambda tid: self._call_handler("POST", f"/api/tasks/{tid}/evidence", "_continue_with_evidence", tid)),
            ):
                with self.subTest(endpoint=label, task_id=bad_id):
                    h = fn(bad_id)
                    self.assertEqual(h.status_code, 400)
                    self.assertEqual(h.json_payload()["msg"], "非法任务号")

    def _call_handler(self, method: str, path: str, method_name: str, tid: str) -> _FakeHandler:
        h = _FakeHandler(path)
        getattr(h, method_name)(tid)
        return h

    def test_oversized_content_length_returns_413(self):
        h = _FakeHandler(
            "/api/tasks",
            body=b"{}",
            content_length=str(MAX_REQUEST_BODY_BYTES + 1),
        )
        h.do_POST()
        self.assertEqual(h.status_code, 413)
        self.assertIn("16MB", h.json_payload()["msg"])

    def test_invalid_json_body_returns_400(self):
        h = _FakeHandler("/api/tasks", body=b"{not-valid-json")
        h.do_POST()
        self.assertEqual(h.status_code, 400)
        self.assertIn("JSON", h.json_payload()["msg"])

    def test_negative_content_length_returns_400(self):
        h = _FakeHandler("/api/tasks", body=b"{}", content_length="-5")
        h.do_POST()
        self.assertEqual(h.status_code, 400)


if __name__ == "__main__":
    unittest.main()
