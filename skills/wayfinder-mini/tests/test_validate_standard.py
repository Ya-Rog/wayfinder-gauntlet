import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from validate_standard import (  # noqa: E402
    BEGIN_MARKER, END_MARKER, compute_approval_sha256, compute_contract_sha256,
    _atomic_write_text, approve_standard, main, seal_standard, validate_standard,
)


def valid_manifest():
    return {
        "schema_version": "2.0",
        "standard_id": "WF-PAYMENTS-001",
        "revision": "R-001",
        "status": "ready",
        "source": {
            "git_sha": "0123456789abcdef0123456789abcdef01234567",
            "dirty": False,
            "working_tree_sha256": None,
        },
        "contract": {
            "destination": "Повторный платёж даёт один однозначный результат",
            "in_scope": ["Повтор запроса"],
            "out_of_scope": ["Смена платёжного провайдера"],
            "constraints": ["Публичная граница API"],
            "failures": ["Ошибка видна без скрытого повтора"],
            "recovery": ["Тот же ключ возвращает прежний результат"],
            "environment": ["Сервер и поддерживаемые браузеры"],
        },
        "decisions": [{"id": "D-001"}, {"id": "D-002"}],
        "criteria": [
            {
                "id": "C-001",
                "polarity": "must",
                "statement": "Повторная отправка создаёт ровно одну операцию",
                "decision_ids": ["D-001"],
                "verification": {
                    "mode": "automated",
                    "procedure": "Запустить проверку повторной отправки",
                    "expected": "Одна операция",
                    "environment": "Тестовый сервер",
                    "automation": {
                        "argv": [sys.executable, "-c", "print('ok')"],
                        "expected_exit_code": 0,
                        "stdout_contains": "ok",
                    },
                },
            },
            {
                "id": "C-002",
                "polarity": "must_not",
                "statement": "Интерфейс не показывает две операции после повтора",
                "decision_ids": [],
                "verification": {
                    "mode": "manual",
                    "procedure": "Повторить запрос после обрыва ответа",
                    "expected": "Видна одна операция",
                    "environment": "Поддерживаемый браузер",
                },
            },
        ],
        "blocking_uncertainties": [],
        "integrity": {"contract_sha256": "0" * 64, "approval_sha256": "0" * 64},
        "approval": {
            "value": True,
            "authority": "human",
            "revision": "R-001",
            "by": "Ярослав",
            "at": "2026-08-24T12:00:00+05:00",
            "contract_sha256": "0" * 64,
        },
    }


def documents(manifest=None):
    manifest = copy.deepcopy(valid_manifest() if manifest is None else manifest)
    map_text = "# Карта\n\n### D-001 — Повтор\n\n### D-002 — Интерфейс\n"
    answer = (
        "# Ключ\n\n"
        "### C-001 — Повторная отправка создаёт ровно одну операцию\n\n"
        "### C-002 — Интерфейс не показывает две операции после повтора\n\n"
        f"{BEGIN_MARKER}\n```json\n{json.dumps(manifest, ensure_ascii=False)}\n```\n{END_MARKER}\n"
    )
    digest = compute_contract_sha256(map_text, answer, manifest)
    manifest["integrity"]["contract_sha256"] = digest
    manifest["approval"]["contract_sha256"] = digest
    manifest["integrity"]["approval_sha256"] = compute_approval_sha256(manifest["approval"])
    answer = (
        "# Ключ\n\n"
        "### C-001 — Повторная отправка создаёт ровно одну операцию\n\n"
        "### C-002 — Интерфейс не показывает две операции после повтора\n\n"
        f"{BEGIN_MARKER}\n```json\n{json.dumps(manifest, ensure_ascii=False)}\n```\n{END_MARKER}\n"
    )
    return map_text, answer


class ValidateStandardTests(unittest.TestCase):
    def assert_error(self, result, code):
        self.assertFalse(result["valid"])
        self.assertIn(code, {item["code"] for item in result["errors"]})

    def test_accepts_ready_neutral_standard(self):
        result = validate_standard(*documents())
        self.assertTrue(result["valid"], result["errors"])
        self.assertTrue(result["ready"])
        self.assertEqual(result["counts"], {"decisions": 2, "criteria": 2, "errors": 0})

    def test_rejects_legacy_schema(self):
        manifest = valid_manifest()
        manifest["schema_version"] = "1.0"
        self.assert_error(validate_standard(*documents(manifest)), "schema.version")

    def test_visible_statement_must_match_exactly(self):
        map_text, answer = documents()
        answer = answer.replace("### C-001 — Повторная отправка", "### C-001 — Почти повторная отправка")
        self.assert_error(validate_standard(map_text, answer), "criterion.visible_mismatch")

    def test_criterion_heading_inside_code_fence_is_not_visible(self):
        map_text, answer = documents()
        answer = answer.replace(
            "### C-001 — Повторная отправка создаёт ровно одну операцию",
            "```text\n### C-001 — Повторная отправка создаёт ровно одну операцию\n```",
        )
        self.assert_error(validate_standard(map_text, answer), "criterion.visible_mismatch")

    def test_decision_heading_inside_code_fence_is_not_visible(self):
        map_text, answer = documents()
        map_text = map_text.replace(
            "### D-001 — Повтор",
            "```markdown\n### D-001 — Повтор\n```",
        )
        self.assert_error(validate_standard(map_text, answer), "decision.missing_in_map")

    def test_extra_visible_decision_is_rejected(self):
        map_text, answer = documents()
        map_text += "\n### D-999 — Лишнее видимое решение\n"
        self.assert_error(validate_standard(map_text, answer), "decision.visible_unknown")

    def test_duplicate_visible_decision_is_rejected(self):
        map_text, answer = documents()
        map_text += "\n### D-001 — Повтор решения\n"
        self.assert_error(validate_standard(map_text, answer), "decision.visible_duplicate")

    def test_change_invalidates_integrity_and_approval(self):
        map_text, answer = documents()
        result = validate_standard(map_text + "\nНовая граница\n", answer)
        self.assert_error(result, "integrity.hash")
        self.assertIn("approval.hash", {item["code"] for item in result["errors"]})

    def test_seal_after_semantic_change_resets_old_approval(self):
        map_text, answer = documents()
        changed_map = map_text + "\nНовое смысловое требование\n"
        _, sealed = seal_standard(changed_map, answer)
        result = validate_standard(changed_map, sealed)
        self.assert_error(result, "standard.not_ready")
        self.assertIn("approval.value", {item["code"] for item in result["errors"]})
        self.assertFalse(result["manifest"]["approval"]["value"])

    def test_explicit_approve_creates_fresh_bound_record(self):
        map_text, answer = documents()
        _, draft = seal_standard(map_text, answer)
        _, approved = approve_standard(
            map_text,
            draft,
            authority="delegated",
            approved_by="Правило проекта",
            approved_at="2026-08-24T13:00:00+05:00",
        )
        result = validate_standard(map_text, approved)
        self.assertTrue(result["valid"], result["errors"])
        self.assertEqual(result["manifest"]["approval"]["by"], "Правило проекта")

    def test_non_ready_status_is_not_executable(self):
        manifest = valid_manifest()
        manifest["status"] = "needs-full-wayfinder"
        self.assert_error(validate_standard(*documents(manifest)), "standard.not_ready")

    def test_open_uncertainty_is_rejected(self):
        manifest = valid_manifest()
        manifest["blocking_uncertainties"] = ["Неизвестна граница"]
        self.assert_error(validate_standard(*documents(manifest)), "uncertainties.open")

    def test_decision_without_criterion_is_allowed(self):
        result = validate_standard(*documents())
        self.assertTrue(result["valid"], result["errors"])

    def test_criterion_without_decision_is_allowed(self):
        result = validate_standard(*documents())
        self.assertTrue(result["valid"], result["errors"])

    def test_automated_mode_without_command_is_neutral(self):
        manifest = valid_manifest()
        del manifest["criteria"][0]["verification"]["automation"]
        result = validate_standard(*documents(manifest))
        self.assertTrue(result["valid"], result["errors"])

    def test_unsafe_argv_is_rejected(self):
        manifest = valid_manifest()
        manifest["criteria"][0]["verification"]["automation"]["argv"] = ["python", "bad\0arg"]
        self.assert_error(validate_standard(*documents(manifest)), "verification.argv")

    def test_stdout_expectations_are_mutually_exclusive(self):
        manifest = valid_manifest()
        manifest["criteria"][0]["verification"]["automation"]["stdout_regex"] = "ok"
        self.assert_error(validate_standard(*documents(manifest)), "verification.stdout_exclusive")

    def test_executor_fields_are_rejected(self):
        manifest = valid_manifest()
        manifest["gauntlet"] = {"workers": 4}
        self.assert_error(validate_standard(*documents(manifest)), "manifest.executor_fields")

    def test_dirty_source_requires_fingerprint(self):
        manifest = valid_manifest()
        manifest["source"]["dirty"] = True
        self.assert_error(validate_standard(*documents(manifest)), "source.working_tree")

    def test_dirty_source_accepts_fingerprint(self):
        manifest = valid_manifest()
        manifest["source"]["dirty"] = True
        manifest["source"]["working_tree_sha256"] = "a" * 64
        result = validate_standard(*documents(manifest))
        self.assertTrue(result["valid"], result["errors"])

    def test_delegated_approval_is_allowed(self):
        manifest = valid_manifest()
        manifest["approval"]["authority"] = "delegated"
        manifest["approval"]["by"] = "Правило проекта"
        result = validate_standard(*documents(manifest))
        self.assertTrue(result["valid"], result["errors"])

    def test_approval_metadata_change_is_detected(self):
        map_text, answer = documents()
        answer = answer.replace('"authority": "human"', '"authority": "delegated"')
        answer = answer.replace('"by": "Ярослав"', '"by": "Самоназначенный AI"')
        self.assert_error(validate_standard(map_text, answer), "approval.integrity")

    def test_missing_visible_criterion_is_rejected(self):
        map_text, answer = documents()
        answer = answer.replace("### C-002 — Интерфейс не показывает две операции после повтора", "Интерфейс")
        self.assert_error(validate_standard(map_text, answer), "criterion.visible_mismatch")

    def test_incomplete_contract_is_rejected(self):
        manifest = valid_manifest()
        manifest["contract"]["recovery"] = []
        self.assert_error(validate_standard(*documents(manifest)), "contract.recovery")

    def test_cli_returns_nonzero_for_tampering(self):
        map_text, answer = documents()
        with tempfile.TemporaryDirectory() as temp:
            map_path = Path(temp) / "map.md"
            answer_path = Path(temp) / "answer-key.md"
            map_path.write_text(map_text + "изменение", encoding="utf-8")
            answer_path.write_text(answer, encoding="utf-8")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main([str(map_path), str(answer_path)])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(stdout.getvalue())["valid"])

    def test_atomic_write_replaces_content_and_leaves_no_service_files(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "answer-key.md"
            path.write_text("до", encoding="utf-8")
            _atomic_write_text(path, "после\n")
            self.assertEqual(path.read_text(encoding="utf-8"), "после\n")
            self.assertEqual(list(Path(temp).glob(".answer-key.md.*.tmp")), [])
            self.assertFalse((Path(temp) / ".answer-key.md.lock").exists())

    def test_atomic_write_failure_keeps_original_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "answer-key.md"
            path.write_text("исходник", encoding="utf-8")
            with mock.patch("validate_standard.os.replace", side_effect=OSError("сбой")):
                with self.assertRaises(OSError):
                    _atomic_write_text(path, "новое содержание")
            self.assertEqual(path.read_text(encoding="utf-8"), "исходник")
            self.assertEqual(list(Path(temp).glob(".answer-key.md.*.tmp")), [])
            self.assertFalse((Path(temp) / ".answer-key.md.lock").exists())


if __name__ == "__main__":
    unittest.main()
