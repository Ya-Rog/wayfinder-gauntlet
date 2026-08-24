import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from source_snapshot import source_snapshot  # noqa: E402


class SourceSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Тест"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "test@example.invalid"], check=True)
        (self.repo / "tracked.txt").write_text("начало\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "tracked.txt"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "начало"], check=True)

    def tearDown(self):
        self.temp.cleanup()

    def test_clean_repository_has_no_fingerprint(self):
        result = source_snapshot(self.repo)
        self.assertFalse(result["dirty"])
        self.assertIsNone(result["working_tree_sha256"])
        self.assertEqual(len(result["git_sha"]), 40)

    def test_changes_are_deterministic(self):
        (self.repo / "tracked.txt").write_text("изменено\n", encoding="utf-8")
        first = source_snapshot(self.repo)
        second = source_snapshot(self.repo)
        self.assertTrue(first["dirty"])
        self.assertEqual(first, second)
        self.assertEqual(len(first["working_tree_sha256"]), 64)

    def test_untracked_content_changes_fingerprint(self):
        extra = self.repo / "new.txt"
        extra.write_text("один", encoding="utf-8")
        first = source_snapshot(self.repo)["working_tree_sha256"]
        extra.write_text("два", encoding="utf-8")
        self.assertNotEqual(first, source_snapshot(self.repo)["working_tree_sha256"])

    def test_non_git_directory_returns_null_triplet(self):
        nested = self.repo / "outside"
        nested.mkdir()
        # Каталог внутри Git всё ещё принадлежит репозиторию; нужен соседний временный каталог.
        with tempfile.TemporaryDirectory() as other:
            self.assertEqual(
                source_snapshot(Path(other)),
                {"git_sha": None, "dirty": None, "working_tree_sha256": None},
            )


if __name__ == "__main__":
    unittest.main()
