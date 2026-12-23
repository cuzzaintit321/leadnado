import os
import secrets
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient


class OriginTests(unittest.TestCase):
    def test_protected_requests(self):
        test_secret = secrets.token_hex(16)
        with patch.dict(os.environ, {"DATABASE_URL": "unused", "ADMIN_PASSWORD": test_secret}):
            from app import app

            client = TestClient(app)
            self.assertEqual(
                client.post("/api/sites", headers={"Origin": "https://other.invalid"}).status_code,
                403,
            )
            self.assertEqual(
                client.post("/api/sites", headers={"Origin": "http://testserver"}).status_code,
                401,
            )
