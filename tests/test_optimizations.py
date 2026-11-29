#!/usr/bin/env python3
"""Tests to verify performance optimizations, bug fixes, and stability enhancements."""
import os
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from src.server.app import app, init_db, ALLOWED_STAGES
from src.pipeline.builder import _pipeline_cmd
from src.core.common import launch_browser


class TestOptimizationsAndFixes(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = Path(self.temp_dir) / "test_opt.db"
        self.client = TestClient(app, headers={"Host": "127.0.0.1", "X-Studio": "1", "Content-Type": "application/json"})

    def test_pipeline_cmd_resolution(self):
        """Verify _pipeline_cmd resolves valid commands for scraper, sheets, summary, and design."""
        py = "python"
        cmd_scraper = _pipeline_cmd(py, "scraper", "scraper.py")
        cmd_sheets = _pipeline_cmd(py, "sheets", "sheets.py")
        cmd_summary = _pipeline_cmd(py, "summary", "summary.py")
        cmd_design = _pipeline_cmd(py, "design", "design.py")

        self.assertIn("scraper", cmd_scraper)
        self.assertIn("sheets", cmd_sheets)
        self.assertIn("summary", cmd_summary)
        self.assertIn("design", cmd_design)

    def test_compatibility_shims_exist(self):
        """Verify compatibility shims exist in src/ so legacy invocations don't 404."""
        repo_root = Path(__file__).resolve().parents[1]
        self.assertTrue((repo_root / "src" / "scraper.py").is_file())
        self.assertTrue((repo_root / "src" / "update_sheet.py").is_file())
        self.assertTrue((repo_root / "src" / "profile_summary.py").is_file())
        self.assertTrue((repo_root / "src" / "design.py").is_file())

    def test_edit_lead_rejects_invalid_stage(self):
        """Verify PUT /api/lead/{handle} rejects invalid stages with 400."""
        def custom_connect():
            c = sqlite3.connect(self.db_path)
            c.row_factory = sqlite3.Row
            return c

        with patch("src.server.app.connect", side_effect=custom_connect), \
             patch("src.server.app.root_for", return_value=Path(self.temp_dir)):
            resp = self.client.put(
                "/api/lead/testhandle",
                json={"stage": "invalid_bogus_stage", "name": "Test Name"},
            )
            self.assertEqual(resp.status_code, 400)
            self.assertIn("Invalid stage", resp.text)

    def test_launch_browser_includes_low_resource_flags(self):
        """Verify launch_browser includes memory-saving and CPU-saving flags for low-end machines."""
        mock_pw = MagicMock()
        mock_pw.chromium.launch.return_value = MagicMock()

        launch_browser(mock_pw, headless=True)
        self.assertTrue(mock_pw.chromium.launch.called)
        _, kwargs = mock_pw.chromium.launch.call_args
        args = kwargs.get("args", [])
        self.assertIn("--disable-dev-shm-usage", args)
        self.assertIn("--disable-gpu", args)
        self.assertIn("--no-sandbox", args)

    def test_database_indexes_created(self):
        """Verify performance indexes are created on leads, revisions, and logs tables."""
        with patch("src.server.app.DB", self.db_path), \
             patch("src.server.app.is_local_mode", return_value=True):
            init_db()

        conn = sqlite3.connect(self.db_path)
        indexes = {r[1] for r in conn.execute("SELECT type, name FROM sqlite_master WHERE type='index'").fetchall()}
        conn.close()

        self.assertIn("idx_leads_batch_updated", indexes)
        self.assertIn("idx_revisions_batch_handle", indexes)
        self.assertIn("idx_logs_batch_handle", indexes)

    def test_save_recording_streaming_size_limit(self):
        """Verify save_recording accepts valid streamed payloads and updates has_recording."""
        mock_request = MagicMock()
        async def fake_stream():
            yield b"x" * 1024
        mock_request.stream = fake_stream

        conn = sqlite3.connect(self.db_path)
        conn.execute("CREATE TABLE IF NOT EXISTS leads(batch TEXT, handle TEXT, stage TEXT DEFAULT 'new', has_recording INTEGER DEFAULT 0, status TEXT DEFAULT 'queued', updated_at TEXT, PRIMARY KEY(batch, handle))")
        conn.execute("INSERT OR REPLACE INTO leads(batch, handle, stage, has_recording) VALUES('2026-10-11', 'testuser', 'new', 0)")
        conn.commit()
        conn.close()

        def custom_connect():
            c = sqlite3.connect(self.db_path)
            c.row_factory = sqlite3.Row
            return c

        site_dir = Path(self.temp_dir) / "testuser" / "site"
        site_dir.mkdir(parents=True)
        (site_dir / "index.html").write_text("dummy site")

        import asyncio
        from src.server.app import save_recording
        with patch("src.server.app.connect", side_effect=custom_connect), \
             patch("src.server.app.is_r2_configured", return_value=False), \
             patch("src.server.app.root_for", return_value=Path(self.temp_dir)):
            res = asyncio.run(save_recording("testuser", mock_request, batch="2026-10-11", screen="desktop"))
            self.assertEqual(res["screen"], "desktop")
            self.assertEqual(res["has_recording"], 1)


if __name__ == "__main__":
    unittest.main()
