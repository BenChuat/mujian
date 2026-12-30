"""The overview contains private host and location data. Check access at its HTTP entry."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import catalog
import database
from app import app


class OverviewAccess(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(database, DATA=root, DECKS=root/"decks", PUBLIC=root/"public"))
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL": ""}))
        database.init_db()
        self.client = TestClient(app, base_url=catalog.BASE, follow_redirects=False)
        self.addCleanup(self.client.close)
        self.metrics = self.enterContext(patch.object(catalog, "snapshot", return_value={"days": 7}))

    def session(self, role):
        token = "overview-fixture-" + role
        with database.db() as conn:
            ident = conn.execute("""INSERT INTO users(email,password,role,verified,profile_completed,quota,created_at)
                VALUES(?,'unused',?,1,1,10000,0)""", (role+"@example.invalid", role)).lastrowid
            conn.execute("INSERT INTO web_sessions VALUES(?,?,?)",
                         (database.digest(token), ident, int(time.time())+600))
        self.client.cookies.set(database.COOKIE, token)

    def test_guest_and_member_cannot_read_or_trigger_metrics(self):
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 401)
        self.assertEqual(self.client.get("/api/admin/storage").status_code, 401)
        self.session("user")
        self.assertEqual(self.client.get("/admin").status_code, 403)
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 403)
        self.assertEqual(self.client.get("/api/admin/storage").status_code, 403)
        self.metrics.assert_not_called()

    def test_capacity_is_lazy_and_cached_separately(self):
        self.session("admin")
        with patch.object(catalog,"DATA",database.DATA),patch.object(catalog,"disk_usage",return_value=1987) as scan:
            self.assertEqual(self.client.get("/admin").status_code,200)
            scan.assert_not_called()
            for _ in range(2):
                result=self.client.get("/api/admin/storage")
                self.assertEqual(result.json()["used"],1987)
                self.assertIn("no-store",result.headers["cache-control"])
            scan.assert_called_once()

    def test_admin_gets_private_metrics_and_invalid_window_is_rejected(self):
        self.session("admin")
        response = self.client.get("/api/admin/overview?days=7&online_page=2")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"days": 7})
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(self.client.get("/api/admin/overview?days=1000").status_code, 422)
        self.assertEqual(self.client.get("/api/admin/overview?online_page=-1").status_code, 422)
        self.metrics.assert_called_once_with(7, 2)
