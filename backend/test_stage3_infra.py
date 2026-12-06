"""Isolated Stage 3 tests for R2 storage, magic-byte validation, MongoDB migration plan, and system health."""

from __future__ import annotations

import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

_TEST_TMP_DIR = tempfile.mkdtemp(prefix="kavach_stage3_test_")
os.environ["AAROH_DB_PATH"] = str(Path(_TEST_TMP_DIR) / "stage3_test.db")
os.environ["AAROH_ENABLE_SCHEDULER"] = "false"
os.environ["AAROH_JWT_SECRET"] = "test-secret-stage3-2026"

from evidence_storage import (  # noqa: E402
    LocalEvidenceStorage,
    S3CompatibleEvidenceStorage,
    validate_evidence_signature,
)
from mongo_migration import (  # noqa: E402
    TABLE_COLLECTION_SPECS,
    build_migration_plan,
    verify_sqlite_schema_alignment,
)
from operations_repository import SQLiteOperationsRepository, ValidationError  # noqa: E402
from platform_repository import PlatformRepository  # noqa: E402


class TestStage3Infrastructure(unittest.TestCase):
    def test_1_magic_byte_validation_accepts_valid_and_rejects_spoofed(self) -> None:
        self.assertEqual(validate_evidence_signature(".jpg", b"\xff\xd8\xff\xe0test"), "image/jpeg")
        self.assertEqual(validate_evidence_signature(".png", b"\x89PNG\r\n\x1a\ntest"), "image/png")
        self.assertEqual(validate_evidence_signature(".webp", b"RIFF1234WEBPtest"), "image/webp")
        self.assertEqual(validate_evidence_signature(".pdf", b"%PDF-1.7\n"), "application/pdf")
        self.assertEqual(validate_evidence_signature(".txt", b"Field note OK"), "text/plain; charset=utf-8")

        with self.assertRaises(ValidationError):
            validate_evidence_signature(".jpg", b"<html>not-a-jpeg</html>")
        with self.assertRaises(ValidationError):
            validate_evidence_signature(".pdf", b"MZ\x90\x00fake-exe")
        with self.assertRaises(ValidationError):
            validate_evidence_signature(".txt", b"hello\x00binary")

    def test_2_r2_storage_adapter_and_fail_closed_config(self) -> None:
        with self.assertRaises(RuntimeError):
            S3CompatibleEvidenceStorage("", "", "", "")

        mock_s3 = MagicMock()
        mock_s3.get_object.return_value = {"Body": io.BytesIO(b"%PDF-1.7\nhello")}
        r2 = S3CompatibleEvidenceStorage(
            bucket="kavach-evidence",
            endpoint_url="https://example.r2.cloudflarestorage.com",
            access_key_id="ak",
            secret_access_key="sk",
            client=mock_s3,
        )
        key = r2.put_bytes("EVD-TEST1.pdf", b"%PDF-1.7\nhello", "application/pdf")
        self.assertEqual(key, "EVD-TEST1.pdf")
        mock_s3.put_object.assert_called_once()

        obj = r2.get_object("EVD-TEST1.pdf")
        self.assertEqual(obj.data, b"%PDF-1.7\nhello")
        self.assertEqual(r2.health_check()["status"], "HEALTHY")

        mock_s3.head_bucket.side_effect = RuntimeError("R2 unreachable")
        self.assertEqual(r2.health_check()["status"], "UNAVAILABLE")

    def test_3_system_health_and_mongo_migration_plan(self) -> None:
        db_path = Path(_TEST_TMP_DIR) / "s3_health.db"
        if db_path.exists():
            db_path.unlink()
        ops = SQLiteOperationsRepository(db_path=db_path)
        ev_dir = Path(_TEST_TMP_DIR) / "ev"
        plat = PlatformRepository(ops, evidence_storage=LocalEvidenceStorage(ev_dir))

        health = plat.get_system_health()
        self.assertEqual(health["sqlite"]["status"], "HEALTHY")
        self.assertEqual(health["mongodb"]["status"], "NOT_CONFIGURED")
        self.assertEqual(health["evidence_storage"]["provider"], "local")
        self.assertEqual(health["evidence_storage"]["status"], "HEALTHY")

        plan = build_migration_plan(db_path)
        self.assertEqual(plan["collections_planned"], len(TABLE_COLLECTION_SPECS))
        self.assertGreaterEqual(plan["total_documents"], 1)

        alignment = verify_sqlite_schema_alignment(db_path)
        self.assertTrue(alignment["schema_aligned"], alignment)
        self.assertEqual(alignment["pk_mismatches"], [])
        self.assertEqual(TABLE_COLLECTION_SPECS["resource_assignments"]["pk"], "id")
        self.assertEqual(TABLE_COLLECTION_SPECS["historical_nwp_forecast_runs"]["pk"], "forecast_row_id")


if __name__ == "__main__":
    unittest.main(verbosity=2)
