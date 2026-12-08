import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from documents import excerpt


class PreviewTests(unittest.TestCase):
    def test_normal_docx_in_worker(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "example.docx"
            with ZipFile(path, "w") as doc:
                doc.writestr("word/document.xml", '<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:t>Review notes</w:t></w:p>')
            self.assertEqual(excerpt(path, ".docx"), "Review notes")

    def test_damaged_document_reports_a_readable_error(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "incomplete.docx"
            path.touch()
            with self.assertRaisesRegex(ValueError, "Cannot preview"):
                excerpt(path, ".docx")
