from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
from vault import Vault


class RecoveryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.docs = self.base / "Documents"
        self.docs.mkdir()
        self.vault = Vault(self.base / "storage")
        self.root = self.vault.add(self.docs)

    def sync(self):
        self.assertEqual(self.vault.scan(self.root), [])
        self.vault.collect_unused()

    def find(self, path):
        with self.vault.db() as db:
            return db.execute("SELECT * FROM items WHERE path=? ORDER BY id DESC", (str(path),)).fetchone()

    def test_rename_move_edit_delete_restart_and_restore_folder(self):
        original = self.docs / "draft.pdf"
        original.write_bytes(b"first edition")
        (self.docs / "Empty").mkdir()
        self.sync()
        first_id = self.find(original)["id"]
        changed = original.rename(self.docs / "assignment.pdf")
        self.sync()
        other = self.docs / "Semester"
        other.mkdir()
        moved = changed.rename(other / changed.name)
        moved.write_bytes(b"second edition")
        self.sync()
        moved.unlink()
        self.sync()
        self.vault = Vault(self.base / "storage")
        row = self.find(moved)
        self.assertEqual(row["id"], first_id)
        self.assertFalse(row["present"])
        with self.vault.db() as db:
            actions = [r[0] for r in db.execute("SELECT action FROM events WHERE item=? ORDER BY id",(first_id,))]
        self.assertEqual(actions, ["First seen","Renamed","Moved","Updated","Original missing"])
        destination = self.base / "Recovered"
        destination.mkdir()
        result = self.vault.restore(self.find(self.docs)["id"],destination)
        self.assertEqual((result / "Semester" / "assignment.pdf").read_bytes(),b"second edition")
        self.assertTrue((result / "Empty").is_dir())
        with self.assertRaises(FileExistsError):
            self.vault.restore(self.find(self.docs)["id"],destination)

    def test_shared_copy_and_explicit_removal(self):
        a, b = self.docs/"a.bin", self.docs/"b.bin"
        for path in (a,b):
            path.write_bytes(b"same")
        self.sync()
        self.assertEqual(len(list(self.vault.objects.iterdir())), 1)
        self.vault.delete_from_vault(self.root,a,False)
        self.sync()
        self.assertIsNone(self.find(a))
        self.assertTrue(a.exists())
        self.assertTrue((self.vault.objects/self.find(b)["blob"]).exists())
        self.vault.add(a)
        self.sync()
        self.assertTrue(self.find(a)["blob"])

    def test_failed_update_preserves_last_good_copy_and_retries(self):
        a = self.docs/"notes.txt"
        a.write_text("initial")
        self.sync()
        a.write_text("updated notes")
        with patch.object(self.vault,"save_bytes",side_effect=OSError("disk full")):
            self.assertTrue(self.vault.scan(self.root))
        restored = self.vault.restore(self.find(a)["id"],self.base)
        self.assertEqual(restored.read_text(),"initial")
        self.sync()
        self.assertEqual((self.vault.objects/self.find(a)["blob"]).read_text(),"updated notes")

    def test_corrupt_copy_and_destination_collision(self):
        a = self.docs/"file"
        a.write_bytes(b"correct")
        self.sync()
        row = self.find(a)
        (self.vault.objects/row["blob"]).write_bytes(b"wrong")
        with self.assertRaises(OSError):
            self.vault.restore(row["id"],self.base)
        self.assertFalse((self.base/"file").exists())
        with self.assertRaises(FileExistsError):
            self.vault.restore(row["id"],self.docs)
        self.assertEqual(a.read_bytes(), b"correct")

    def test_delete_nested_tree_preserves_originals_shared_copies_and_exclusion(self):
        sub = self.docs / "Course"
        sub.mkdir()
        a, b = sub / "notes.txt", self.docs / "notes.txt"
        for path in (a,b):
            path.write_text("same bytes")
        self.sync()
        item = self.find(a)
        self.vault.delete_from_vault(self.root,sub,True)
        self.vault = Vault(self.base / "storage")
        self.sync()
        self.assertIsNone(self.find(a))
        self.assertIsNone(self.find(sub))
        self.assertEqual(a.read_text(),"same bytes")
        self.assertEqual(self.find(b)["blob"],item["blob"])
        self.assertTrue((self.vault.objects/item["blob"]).is_file())
        with self.vault.db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM events WHERE item=?", (item["id"],)).fetchone())
        self.vault.add(sub)
        self.sync()
        self.assertTrue(self.find(a)["present"])

    def test_delete_individual_file_removes_location_and_last_saved_copy(self):
        original = self.base / "Resume.docx"
        original.write_bytes(b"test file")
        root = self.vault.add(original)
        self.vault.scan(root)
        blob = self.find(original)["blob"]
        self.vault.delete_from_vault(root, original, False)
        self.assertIsNone(self.find(original))
        with self.vault.db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM roots WHERE id=?", (root,)).fetchone())
        self.assertFalse((self.vault.objects/blob).exists())
        self.assertTrue(original.is_file())

    def test_invalid_object_identifier_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "identifier"):
            self.vault.blob_path("invalid")
        self.assertEqual(self.vault.blob_path("f"*64).parent, self.vault.objects)

    def test_legacy_disabled_copy_can_be_resumed(self):
        a = self.docs / "legacy.txt"
        a.write_text("sample")
        self.sync()
        item = self.find(a)["id"]
        with self.vault.db() as db:
            db.execute("UPDATE items SET keep=0, blob=NULL WHERE id=?", (item,))
        self.sync()
        self.assertIsNone(self.find(a)["blob"])
        self.vault.resume_copy(item)
        self.sync()
        self.assertTrue(self.find(a)["blob"])

    def test_overlap_and_unplugged_source(self):
        self.sync()
        with self.assertRaises(ValueError):
            self.vault.add(self.docs)
        self.docs.rename(self.base/"offline")
        with self.assertRaises(OSError):
            self.vault.scan(self.root)
        self.assertTrue(self.find(self.docs)["present"])


if __name__ == "__main__":
    main()
