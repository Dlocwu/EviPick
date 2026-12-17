import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from evipick_agent.jd_login import has_saved_login_state
from evipick_agent.tools.jd_browser import JDBrowserConfig


class JDLoginStateTests(unittest.TestCase):
    def _config(self, profile: str) -> JDBrowserConfig:
        return JDBrowserConfig(cli_path="playwright-cli", profile_dir=profile)

    def test_detects_unexpired_auth_cookies_without_values(self):
        with tempfile.TemporaryDirectory() as directory:
            cookie_path = Path(directory) / "Default" / "Cookies"
            cookie_path.parent.mkdir(parents=True)
            connection = sqlite3.connect(str(cookie_path))
            connection.execute(
                "CREATE TABLE cookies (host_key TEXT,name TEXT,expires_utc INTEGER)"
            )
            future = int((time.time() + 11644473600 + 3600) * 1_000_000)
            connection.executemany(
                "INSERT INTO cookies VALUES (?,?,?)",
                [(".jd.com", "pin", future), (".jd.com", "thor", future)],
            )
            connection.commit()
            connection.close()
            self.assertTrue(has_saved_login_state(self._config(directory)))

    def test_expired_or_incomplete_cookies_are_not_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            cookie_path = Path(directory) / "Default" / "Cookies"
            cookie_path.parent.mkdir(parents=True)
            connection = sqlite3.connect(str(cookie_path))
            connection.execute(
                "CREATE TABLE cookies (host_key TEXT,name TEXT,expires_utc INTEGER)"
            )
            expired = int((time.time() + 11644473600 - 3600) * 1_000_000)
            connection.execute(
                "INSERT INTO cookies VALUES (?,?,?)", (".jd.com", "pin", expired)
            )
            connection.commit()
            connection.close()
            self.assertFalse(has_saved_login_state(self._config(directory)))


if __name__ == "__main__":
    unittest.main()
