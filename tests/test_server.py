import json
import tempfile
import threading
import unittest
from datetime import date, timedelta
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from urllib.parse import quote
from unittest.mock import patch

from evipick_agent.core.agent import EviPickAgent
from evipick_agent.core.conversation import ConversationManager
from evipick_agent.price.history import PriceHistoryStore
from evipick_agent.entrypoints.server import create_server
from evipick_agent.tools import build_mock_registry


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.monitor_db_path = cls.temp_dir.name + "/prices.sqlite3"
        agent = EviPickAgent(
            build_mock_registry(
                today=date(2026, 9, 15),
                monitor_db_path=cls.monitor_db_path,
            )
        )
        cls.manager = ConversationManager(agent)
        cls.manager.agent.price_history_store = PriceHistoryStore(cls.monitor_db_path)
        cls.manager.agent.price_history_store.record_history_points(
            "1001",
            [
                {"date": (date.today() - timedelta(days=1)).isoformat(), "price_cents": 10000},
                {"date": date.today().isoformat(), "price_cents": 9000},
            ],
            source="test_import",
            title="测试商品",
        )
        cls.server = create_server(cls.manager, port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)
        cls.temp_dir.cleanup()

    def test_health(self):
        with urlopen(self.base_url + "/health", timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload["status"], "ok")

    def test_readiness_reports_data_source(self):
        with urlopen(self.base_url + "/ready", timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(payload["data_source"], "custom")

    def test_multi_turn_chat_and_session_management(self):
        first = self._post("/v1/chat", {"message": "预算1000，推荐降噪蓝牙耳机"})
        second = self._post(
            "/v1/chat",
            {"session_id": first["session_id"], "message": "那现在能买吗？"},
        )
        self.assertEqual(second["turn_id"], 2)
        self.assertEqual(second["intent"], "timing_advice")

        with urlopen(
            self.base_url + "/v1/sessions/" + first["session_id"], timeout=2
        ) as response:
            summary = json.loads(response.read().decode("utf-8"))
        self.assertEqual(len(summary["turns"]), 2)

        request = Request(
            self.base_url + "/v1/sessions/" + first["session_id"], method="DELETE"
        )
        with urlopen(request, timeout=2) as response:
            deleted = json.loads(response.read().decode("utf-8"))
        self.assertTrue(deleted["deleted"])

    def test_rejects_unknown_session(self):
        with self.assertRaises(HTTPError) as context:
            self._post("/v1/chat", {"session_id": "0" * 32, "message": "继续"})
        self.assertEqual(context.exception.code, 404)

    def test_create_list_read_and_cancel_price_monitor(self):
        created = self._post(
            "/v1/chat",
            {"message": "机械键盘降到600元提醒我"},
        )
        self.assertIn("降价监控已创建", created["answer"])
        monitor_id = created["answer"].split("任务编号：", 1)[1].splitlines()[0]

        with urlopen(self.base_url + "/v1/monitors", timeout=2) as response:
            listing = json.loads(response.read().decode("utf-8"))
        self.assertTrue(any(item["monitor_id"] == monitor_id for item in listing["monitors"]))

        with urlopen(self.base_url + "/v1/monitors/" + monitor_id, timeout=2) as response:
            monitor = json.loads(response.read().decode("utf-8"))
        self.assertEqual(monitor["target_price_cents"], 60000)

        request = Request(
            self.base_url + "/v1/monitors/" + monitor_id,
            method="DELETE",
        )
        with urlopen(request, timeout=2) as response:
            cancelled = json.loads(response.read().decode("utf-8"))
        self.assertTrue(cancelled["cancelled"])

    def test_price_history_returns_daily_points_and_quality(self):
        with urlopen(self.base_url + "/v1/prices/1001/history?days=180", timeout=2) as response:
            history = json.loads(response.read().decode("utf-8"))
        self.assertEqual(history["sku_id"], "1001")
        self.assertEqual(len(history["points"]), 2)
        self.assertEqual(history["summary"]["history_quality"], "collecting")
        self.assertEqual(history["points"][0]["sources"], ["test_import"])

    def test_price_history_accepts_encoded_ebay_item_id(self):
        sku_id = "v1|123456789|0"
        self.manager.agent.price_history_store.record_history_points(
            sku_id, [{"date": date.today().isoformat(), "price_cents": 7999}], source="ebay_browse_api"
        )
        with urlopen(self.base_url + "/v1/prices/" + quote(sku_id, safe="") + "/history", timeout=2) as response:
            history = json.loads(response.read().decode("utf-8"))
        self.assertEqual(history["sku_id"], sku_id)
        self.assertEqual(history["points"][-1]["last_price_cents"], 7999)

    def test_price_history_rejects_path_separators(self):
        self._assert_error("/v1/prices/a%2Fb/history", 404, "NOT_FOUND")

    def test_readiness_failure_returns_json_error(self):
        with patch.object(self.manager.agent, "readiness", side_effect=RuntimeError("private detail")):
            self._assert_error("/ready", 503, "READINESS_FAILED")

    def test_monitor_storage_failures_return_json_errors(self):
        store = self.manager.agent.monitor_store
        with patch.object(store, "get", side_effect=RuntimeError("private detail")):
            self._assert_error("/v1/monitors/" + "a" * 16, 500, "MONITOR_READ_FAILED")
        with patch.object(store, "cancel", side_effect=RuntimeError("private detail")):
            self._assert_error("/v1/monitors/" + "a" * 16, 500, "MONITOR_CANCEL_FAILED", "DELETE")

    def test_disabled_monitor_storage_returns_service_unavailable(self):
        with patch.object(self.manager.agent, "monitor_store", None):
            for method in ("GET", "DELETE"):
                self._assert_error("/v1/monitors/" + "a" * 16, 503, "MONITOR_UNAVAILABLE", method)

    def test_session_storage_failures_return_json_errors(self):
        path = "/v1/sessions/" + "a" * 32
        with patch.object(self.manager, "session_summary", side_effect=RuntimeError("private detail")):
            self._assert_error(path, 500, "SESSION_READ_FAILED")
        with patch.object(self.manager, "delete_session", side_effect=RuntimeError("private detail")):
            self._assert_error(path, 500, "SESSION_DELETE_FAILED", "DELETE")

    def test_rejects_content_type_containing_json_as_substring(self):
        request = Request(self.base_url + "/v1/chat", data=b'{"message":"hello"}',
                          headers={"Content-Type": "text/application/json"}, method="POST")
        with self.assertRaises(HTTPError) as context:
            urlopen(request, timeout=2)
        self.assertEqual(context.exception.code, 400)

    def test_non_ascii_api_key_is_rejected_without_crashing(self):
        with patch.object(self.server, "api_key", "test-secret"):
            request = Request(self.base_url + "/v1/monitors", headers={"X-EviPick-API-Key": "wrong-\u00e9"})
            with self.assertRaises(HTTPError) as context:
                urlopen(request, timeout=2)
            self.assertEqual(context.exception.code, 401)

    def _assert_error(self, path, status, code, method="GET"):
        with self.assertRaises(HTTPError) as context:
            urlopen(Request(self.base_url + path, method=method), timeout=2)
        self.assertEqual(context.exception.code, status)
        with context.exception as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload["error"]["code"], code)
        self.assertNotIn("private detail", json.dumps(payload))

    def test_api_key_protects_v1_routes_but_not_health(self):
        server = create_server(self.manager, port=0, api_key="test-secret")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = "http://127.0.0.1:%d" % server.server_address[1]
        try:
            with urlopen(base_url + "/health", timeout=2) as response:
                self.assertEqual(response.status, 200)

            unauthorized = Request(
                base_url + "/v1/chat",
                data=b'{"message":"hello"}',
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as context:
                urlopen(unauthorized, timeout=2)
            self.assertEqual(context.exception.code, 401)

            authorized = Request(
                base_url + "/v1/chat",
                data='{"message":"你好"}'.encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer test-secret",
                },
                method="POST",
            )
            with urlopen(authorized, timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
            self.assertEqual(payload["intent"], "open_ended")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def _post(self, path, payload):
        request = Request(
            self.base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            return json.loads(response.read().decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
