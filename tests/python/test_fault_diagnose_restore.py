import importlib.machinery
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import storq

STORQ_FILE_HEADER_SIZE = 128
STORQ_PAGE_CHECKSUM_OFFSET = 24


class FaultDiagnoseRestoreTest(unittest.TestCase):
    def test_diagnose_corrupt_storq_file_and_restore_verified_backup(self) -> None:
        native_module_path = getattr(storq._native, "__file__", None)
        self.assertIsNotNone(native_module_path)
        self.assertTrue(
            any(native_module_path.endswith(suffix) for suffix in importlib.machinery.EXTENSION_SUFFIXES)
        )
        self.assertTrue(callable(storq.create_storq_database))
        self.assertIsNotNone(storq.RecordManager)

        with tempfile.TemporaryDirectory(prefix="storq-fault-test-") as directory:
            self._exercise_corruption_and_restore(Path(directory))

    def _exercise_corruption_and_restore(self, directory: Path) -> None:
        database = directory / "faulty.storq"
        backup = directory / "verified-backup.storq"

        storq.create_storq_database(database, 4096)
        records = storq.RecordManager(database)
        records.open()
        try:
            record_id = records.insert({"id": 7, "name": "known-good"})
        finally:
            records.close()
        shutil.copy2(database, backup)

        metadata_page_checksum_offset = STORQ_FILE_HEADER_SIZE + STORQ_PAGE_CHECKSUM_OFFSET
        with database.open("r+b") as file:
            file.seek(metadata_page_checksum_offset)
            original_byte = file.read(1)
            self.assertEqual(len(original_byte), 1)
            file.seek(metadata_page_checksum_offset)
            file.write(bytes([original_byte[0] ^ 0x01]))
            file.flush()
            os.fsync(file.fileno())

        with self.assertRaisesRegex(storq._native.StorqNativeError, "checksum mismatch"):
            storq.inspect_storq_database(database)

        shutil.copy2(backup, database)
        restored_metadata = storq.inspect_storq_database(database)
        self.assertGreaterEqual(restored_metadata.page_count, 2)

        restored_records = storq.RecordManager(database)
        restored_records.open()
        try:
            self.assertEqual(
                restored_records.read(record_id),
                {"id": 7, "name": "known-good"},
            )
        finally:
            restored_records.close()


if __name__ == "__main__":
    unittest.main()
