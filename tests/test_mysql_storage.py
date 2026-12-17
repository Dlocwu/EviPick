import unittest

from evipick_agent.storage.mysql import initialize_mysql_schema, mysql_config_from_url


class _MigrationCursor:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql, args=None):
        self.connection.executed.append((sql, args))
        if sql.startswith("INSERT INTO schema_migrations"):
            self.connection.applied.add(args[0])

    def fetchall(self):
        return [{"version": version} for version in sorted(self.connection.applied)]


class _MigrationConnection:
    def __init__(self):
        self.applied = set()
        self.executed = []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return _MigrationCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass


class MySQLStorageTests(unittest.TestCase):
    def test_parses_mysql_url_and_decodes_credentials(self):
        config = mysql_config_from_url(
            "mysql://evipick:p%40ss@db.example:3307/evipick?charset=utf8mb4"
        )
        self.assertEqual(config["host"], "db.example")
        self.assertEqual(config["port"], 3307)
        self.assertEqual(config["password"], "p@ss")
        self.assertEqual(config["database"], "evipick")

    def test_rejects_non_mysql_url(self):
        with self.assertRaises(ValueError):
            mysql_config_from_url("postgresql://localhost/evipick")

    def test_initializer_applies_numbered_migrations_once(self):
        connection = _MigrationConnection()
        connect = lambda **config: connection

        initialize_mysql_schema("mysql://evipick:secret@localhost/evipick", connect=connect)

        self.assertEqual(
            connection.applied,
            {
                "001_identity_sessions_memory",
                "002_add_identity_foreign_keys",
            },
        )
        executed_sql = "\n".join(sql for sql, _ in connection.executed)
        self.assertIn("CREATE TABLE IF NOT EXISTS users", executed_sql)
        self.assertIn("CONSTRAINT fk_session_user", executed_sql)
        first_alter_count = executed_sql.count("ALTER TABLE")

        initialize_mysql_schema("mysql://evipick:secret@localhost/evipick", connect=connect)

        all_sql = "\n".join(sql for sql, _ in connection.executed)
        self.assertEqual(all_sql.count("ALTER TABLE"), first_alter_count)
        self.assertEqual(connection.commits, 2)
        self.assertEqual(connection.rollbacks, 0)


if __name__ == "__main__":
    unittest.main()
