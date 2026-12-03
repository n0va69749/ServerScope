import os
import tempfile
import unittest

_db_file = tempfile.NamedTemporaryFile(prefix="serverscope-test-", suffix=".db", delete=False)
_db_file.close()
os.environ["DATABASE_URL"] = "sqlite:///" + _db_file.name
os.environ["COOKIE_SECURE"] = "false"

from fastapi.testclient import TestClient
from serverscope.web.main import app


class WebApplicationTests(unittest.TestCase):
    def test_health_route(self):
        with TestClient(app) as client:
            response = client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_dashboard_renders_without_oauth_configuration(self):
        with TestClient(app) as client:
            response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("서버 개요", response.text)
        self.assertIn("디스코드 연결 설정 대기 중", response.text)


    def test_public_home_always_renders_landing_view(self):
        with TestClient(app) as client:
            response = client.get("/home")
        self.assertEqual(response.status_code, 200)
        self.assertIn("DISCORD SERVER REVIEW", response.text)
        self.assertIn("디스코드로 계속하기", response.text)
        self.assertNotIn('id="server-count"', response.text)

    def test_public_home_route_renders_public_landing(self):
        with TestClient(app) as client:
            response = client.get("/home")
        self.assertEqual(response.status_code, 200)
        self.assertIn("DISCORD SERVER REVIEW", response.text)

    def test_private_api_requires_login(self):
        with TestClient(app) as client:
            response = client.get("/api/me")
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
