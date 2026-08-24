import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from migrate_v1 import MigrationError, main, migrate_documents  # noqa: E402
from validate_standard import BEGIN_MARKER, END_MARKER, extract_manifest  # noqa: E402


def legacy_manifest(*, dirty=False):
    return {
        "schema_version": "1.0",
        "standard_id": "WF-PAYMENTS-001",
        "revision": "R-009",
        "confirmed": {
            "value": True,
            "revision": "R-009",
            "by": "Ярослав",
            "at": "2026-08-17T17:00:00+05:00",
        },
        "source": {
            "git_sha": "0123456789abcdef0123456789abcdef01234567",
            "dirty": dirty,
        },
        "observable_contract": {
            "public_input_or_action": "Пользователь повторно отправляет платёж",
            "result_shape": "Один результат с идентификатором операции",
            "failures": "Явная ошибка без скрытого повтора",
            "environment_platforms": "Тестовый сервер",
            "constraints": "Один ключ на запрос",
            "recovery": "Повтор возвращает прежний результат",
        },
        "decisions": [{"id": "D-001", "criterion_ids": ["C-001"]}],
        "criteria": [{
            "id": "C-001",
            "statement": "Повторная отправка создаёт ровно одну операцию",
            "decision_ids": ["D-001"],
            "verification": {
                "type": "automated_test",
                "argv": [sys.executable, "-c", "print('ok')"],
                "procedure": "Запустить тест повторной отправки",
                "expected": "Код завершения 0",
            },
        }],
        "blocking_uncertainties": [],
    }


def legacy_documents(manifest=None, visible_statement=None):
    manifest = legacy_manifest() if manifest is None else manifest
    visible_statement = visible_statement or manifest["criteria"][0]["statement"]
    map_text = "# Карта\n\n### D-001 — Повтор\n"
    answer_text = (
        "# Ключ\n\n"
        f"### C-001 — {visible_statement}\n\n"
        f"{BEGIN_MARKER}\n```json\n{json.dumps(manifest, ensure_ascii=False)}\n```\n{END_MARKER}\n"
    )
    return map_text, answer_text


class MigrateV1Tests(unittest.TestCase):
    def test_creates_new_draft_without_copying_confirmation(self):
        new_map, new_answer, manifest = migrate_documents(*legacy_documents())
        self.assertTrue(new_map.startswith("> Миграция 1.0 → 2.0"))
        self.assertEqual(manifest["schema_version"], "2.0")
        self.assertEqual(manifest["revision"], "R-010")
        self.assertEqual(manifest["status"], "draft")
        self.assertNotIn("confirmed", manifest)
        self.assertFalse(manifest["approval"]["value"])
        self.assertIsNone(manifest["approval"]["authority"])
        self.assertIsNone(manifest["approval"]["by"])
        self.assertIsNone(manifest["approval"]["at"])
        self.assertEqual(
            manifest["criteria"][0]["statement"],
            "Повторная отправка создаёт ровно одну операцию",
        )
        self.assertEqual(
            manifest["criteria"][0]["verification"]["automation"]["argv"],
            legacy_manifest()["criteria"][0]["verification"]["argv"],
        )
        embedded, error = extract_manifest(new_answer)
        self.assertIsNone(error)
        self.assertEqual(embedded, manifest)
        self.assertEqual(manifest["integrity"]["contract_sha256"], manifest["approval"]["contract_sha256"])

    def test_rejects_visible_statement_mismatch(self):
        with self.assertRaisesRegex(MigrationError, "не может выбрать одну из версий"):
            migrate_documents(*legacy_documents(visible_statement="Другая формулировка"))

    def test_rejects_criterion_visible_only_inside_code_fence(self):
        map_text, answer_text = legacy_documents()
        answer_text = answer_text.replace(
            "### C-001 — Повторная отправка создаёт ровно одну операцию",
            "```text\n### C-001 — Повторная отправка создаёт ровно одну операцию\n```",
        )
        with self.assertRaisesRegex(MigrationError, "нет в видимой части"):
            migrate_documents(map_text, answer_text)

    def test_rejects_one_way_links_instead_of_guessing(self):
        manifest = legacy_manifest()
        manifest["decisions"][0]["criterion_ids"] = []
        with self.assertRaisesRegex(MigrationError, "Двусторонние связи"):
            migrate_documents(*legacy_documents(manifest))

    def test_dirty_source_is_not_falsely_fingerprinted(self):
        _, _, manifest = migrate_documents(*legacy_documents(legacy_manifest(dirty=True)))
        self.assertEqual(
            manifest["source"],
            {"git_sha": None, "dirty": None, "working_tree_sha256": None},
        )
        self.assertTrue(any("источник нужно зафиксировать заново" in item for item in manifest["blocking_uncertainties"]))

    def test_cli_writes_separate_directory_and_refuses_overwrite(self):
        map_text, answer_text = legacy_documents()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir = root / ".wayfinder"
            source_dir.mkdir()
            map_path = source_dir / "map.md"
            answer_path = source_dir / "answer-key.md"
            map_path.write_text(map_text, encoding="utf-8")
            answer_path.write_text(answer_text, encoding="utf-8")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                first_code = main([str(map_path), str(answer_path)])
            first_result = json.loads(stdout.getvalue())
            self.assertEqual(first_code, 0)
            self.assertTrue(first_result["requires_new_approval"])
            self.assertTrue((source_dir / "migrated-v2" / "map.md").exists())
            self.assertEqual(map_path.read_text(encoding="utf-8"), map_text)
            self.assertEqual(answer_path.read_text(encoding="utf-8"), answer_text)

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                second_code = main([str(map_path), str(answer_path)])
            self.assertEqual(second_code, 1)
            self.assertIn("не перезаписывает", json.loads(stdout.getvalue())["error"])

    def test_cli_mismatch_leaves_no_output_files(self):
        map_text, answer_text = legacy_documents(visible_statement="Другая формулировка")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            map_path = root / "map.md"
            answer_path = root / "answer-key.md"
            output_dir = root / "result"
            map_path.write_text(map_text, encoding="utf-8")
            answer_path.write_text(answer_text, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                code = main([str(map_path), str(answer_path), "--output-dir", str(output_dir)])
            self.assertEqual(code, 1)
            self.assertFalse((output_dir / "map.md").exists())
            self.assertFalse((output_dir / "answer-key.md").exists())


if __name__ == "__main__":
    unittest.main()
