import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app
import catalog


class UploadErrors(unittest.TestCase):
    def test_upload_failures_can_be_matched_without_logging_the_filename(self):
        client = TestClient(app, base_url=catalog.BASE)
        self.addCleanup(client.close)
        params = {"filename":"private-test-title.pptx", "size":1}

        def check(status, category):
            with self.assertLogs("ppt.upload", level="WARNING") as captured:
                response = client.post("/api/decks", params=params, content=b"x")
            self.assertEqual(response.status_code, status)
            self.assertIsInstance(response.json()["detail"], str)
            reference = response.headers["X-Request-ID"]
            self.assertRegex(reference, r"^[0-9a-f]{12}$")
            self.assertIn(f"ref={reference} status={status} error={category}", captured.output[0])
            self.assertNotIn(params["filename"], captured.output[0] + response.text)
            return reference

        rejected = check(401, "http")
        with patch.object(catalog, "require_user", side_effect=OSError(params["filename"])):
            unexpected = check(500, "OSError")
        self.assertNotEqual(rejected, unexpected)
        self.assertNotIn("X-Request-ID", client.get("/healthz").headers)
