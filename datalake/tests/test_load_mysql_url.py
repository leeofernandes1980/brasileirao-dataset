import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipelines"))
import load_mysql

# Senha FALSA, só para o teste: cobre os caracteres que quebram URL montada à mão.
FAKE_PASSWORD = "p@ss:w/rd#1%2F ?&=+x"


class BuildMysqlUrlTest(unittest.TestCase):
    def test_accepts_any_character_in_password_and_user(self):
        url = load_mysql.build_mysql_url("us@er:x", FAKE_PASSWORD, "localhost", "3306", "brasileirao_datalake")
        self.assertEqual(url.password, FAKE_PASSWORD)
        self.assertEqual(url.username, "us@er:x")
        self.assertEqual(url.host, "localhost")
        self.assertEqual(url.port, 3306)
        self.assertEqual(url.database, "brasileirao_datalake")
        self.assertEqual(url.drivername, "mysql+pymysql")
        self.assertEqual(url.query["charset"], "utf8mb4")

    def test_rendered_string_round_trips(self):
        url = load_mysql.build_mysql_url("root", FAKE_PASSWORD, "127.0.0.1", 3306, "db")
        text = url.render_as_string(hide_password=False)
        # a senha crua não pode aparecer: @ : / # precisam estar escapados
        self.assertNotIn(FAKE_PASSWORD, text)
        parsed = make_url(text)
        self.assertEqual(parsed.password, FAKE_PASSWORD)
        self.assertEqual(parsed.host, "127.0.0.1")
        self.assertEqual(parsed.database, "db")

    def test_without_database_for_create_database(self):
        for empty in ("", None):
            self.assertIsNone(load_mysql.build_mysql_url("root", "x", "localhost", 3306, empty).database)

    def test_password_is_hidden_in_repr(self):
        url = load_mysql.build_mysql_url("root", FAKE_PASSWORD, "localhost", 3306, "db")
        self.assertNotIn("p@ss", repr(url))


class BuildEngineTest(unittest.TestCase):
    def test_engine_gets_url_from_environment_without_connecting(self):
        env = {"MYSQL_HOST": "h", "MYSQL_PORT": "3307", "MYSQL_USER": "u",
               "MYSQL_PASSWORD": FAKE_PASSWORD, "MYSQL_DATABASE": "d"}
        with patch.dict(os.environ, env), patch.object(load_mysql, "create_engine") as ce:
            load_mysql._build_engine()
            url = ce.call_args.args[0]
            self.assertEqual((url.username, url.password, url.host, url.port, url.database),
                             ("u", FAKE_PASSWORD, "h", 3307, "d"))
            self.assertTrue(ce.call_args.kwargs["pool_pre_ping"])
            load_mysql._build_engine(database="")
            self.assertIsNone(ce.call_args.args[0].database)


if __name__ == "__main__":
    unittest.main()
