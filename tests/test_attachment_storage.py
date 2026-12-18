import tempfile
import unittest
from pathlib import Path

from flask import Flask

from app.suggestion_details import (
    _attachment_directory,
    _legacy_attachment_path,
    _stored_attachment_path,
)


class PersistentAttachmentPathTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.app = Flask(
            __name__,
            instance_path=str(self.root / "release-instance"),
            instance_relative_config=True,
        )
        self.app.config["UPLOADS_ROOT"] = str(self.root / "persistent-uploads")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_attachment_directory_is_outside_release_instance(self):
        with self.app.app_context():
            path = _attachment_directory(15)
            self.assertEqual(
                path,
                (self.root / "persistent-uploads" / "suggestions" / "15").resolve(),
            )
            self.assertNotIn("release-instance", str(path))

    def test_stored_name_resolves_inside_submission_directory(self):
        with self.app.app_context():
            path = _stored_attachment_path(15, "photo.jpg")
            self.assertEqual(path, _attachment_directory(15) / "photo.jpg")
            self.assertIsNone(_stored_attachment_path(15, "../outside.jpg"))

    def test_legacy_path_is_supported_but_confined_to_submission(self):
        with self.app.app_context():
            legacy_root = (
                self.root / "release-instance" / "uploads" / "suggestions" / "15"
            )
            legacy_root.mkdir(parents=True)
            photo = legacy_root / "old-photo.jpg"
            photo.write_bytes(b"legacy")
            resolved = _legacy_attachment_path(
                15, "uploads/suggestions/15/old-photo.jpg"
            )
            self.assertEqual(resolved, photo.resolve())
            self.assertIsNone(
                _legacy_attachment_path(15, "uploads/suggestions/16/other.jpg")
            )
            self.assertIsNone(
                _legacy_attachment_path(15, "uploads/suggestions/15/../../outside.jpg")
            )


if __name__ == "__main__":
    unittest.main()
