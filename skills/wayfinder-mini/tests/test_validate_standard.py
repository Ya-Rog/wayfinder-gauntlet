import copy
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from validate_standard import BEGIN_MARKER, END_MARKER, main, validate_standard  # noqa: E402


def valid_manifest():
    return {
        "schema_version": "1.0",
        "standard_id": "WF-PAYMENTS-001",
        "revision": "R-001",
        "confirmed": {
            "value": True,
            "revision": "R-001",
            "by": "Ярослав",
            "at": "2026-08-17T17:00:00+05:00",
        },
        "source": {
            "git_sha": "0123456789abcdef0123456789abcdef01234567",
            "dirty": False,
        },
        "observable_contract": {
            "public_input_or_action": "Пользователь повторно отправляет платёж",
            "result_shape": "Один результат с идентификатором операции",
            "failures": "Явная ошибка без скрытого повтора",
            "environment_platforms": "Поддерживаемые сервер и браузеры",
            "constraints": "Один ключ идемпотентности на запрос",
            "recovery": "Повтор с тем же ключом возвращает прежний результат",
        },
        "decisions": [
            {"id": "D-001", "criterion_ids": ["C-001", "C-002"]},
            {"id": "D-002", "criterion_ids": ["C-002"]},
        ],
        "criteria": [
            {
                "id": "C-001",
                "statement": "Повторная отправка создаёт ровно одну операцию",
                "decision_ids": ["D-001"],
                "verification": {
                    "type": "automated_test",
                    "argv": [sys.executable, "-c", "print('ok')"],
                    "procedure": "Запустить тест повторной отправки",
                    "expected": "Код завершения 0",
                },
            },
            {
                "id": "C-002",
                "statement": "После повтора пользователь видит однозначное состояние",
                "decision_ids": ["D-001", "D-002"],
                "verification": {
                    "type": "manual_observation",
                    "procedure": "Оборвать ответ и повторить запрос",
                    "expected": "Видна одна операция",
                },
            },
        ],
        "blocking_uncertainties": [],
    }


def documents(manifest=None):
    manifest = valid_manifest() if manifest is None else manifest
    map_text = """# Карта\n\n### D-001 — Владение повтором\n\n### D-002 — Состояние интерфейса\n"""
    answer_text = f"""# Ключ\n\n### C-001 — Один результат\n\n### C-002 — Понятное состояние\n\n{BEGIN_MARKER}\n```json\n{json.dumps(manifest, ensure_ascii=False)}\n```\n{END_MARKER}\n"""
    return map_text, answer_text


class ValidateStandardTests(unittest.TestCase):
    def assert_error(self, result, code):
        self.assertFalse(result["valid"])
        self.assertIn(code, {error["code"] for error in result["errors"]})

    def test_valid_standard(self):
        map_text, answer_text = documents()
        result = validate_standard(map_text, answer_text)
        self.assertTrue(result["valid"], result["errors"])
        self.assertEqual(result["counts"], {"decisions": 2, "criteria": 2, "errors": 0})

    def test_rejects_unconfirmed_revision(self):
        manifest = valid_manifest()
        manifest["confirmed"]["value"] = False
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "confirmed.value")

    def test_rejects_unknown_schema_version(self):
        manifest = valid_manifest()
        manifest["schema_version"] = "2.0"
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "schema.version")

    def test_rejects_duplicate_decision_id(self):
        manifest = valid_manifest()
        manifest["decisions"].append(copy.deepcopy(manifest["decisions"][0]))
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "decision.duplicate")

    def test_rejects_one_way_coverage(self):
        manifest = valid_manifest()
        manifest["criteria"][1]["decision_ids"] = ["D-002"]
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "coverage.decision_only")

    def test_rejects_missing_visible_criterion(self):
        map_text, answer_text = documents()
        answer_text = answer_text.replace("### C-001 — Один результат\n\n", "")
        result = validate_standard(map_text, answer_text)
        self.assert_error(result, "criterion.missing_in_key")

    def test_rejects_open_blocking_uncertainty(self):
        manifest = valid_manifest()
        manifest["blocking_uncertainties"] = ["U-001"]
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "uncertainties.open")

    def test_rejects_invalid_verification_type(self):
        manifest = valid_manifest()
        manifest["criteria"][0]["verification"]["type"] = "looks_good"
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "verification.kind")

    def test_rejects_missing_frozen_statement(self):
        manifest = valid_manifest()
        del manifest["criteria"][0]["statement"]
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "criterion.statement")

    def test_rejects_machine_verification_without_argv(self):
        manifest = valid_manifest()
        del manifest["criteria"][0]["verification"]["argv"]
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "verification.argv")

    def test_rejects_shell_even_with_argv(self):
        manifest = valid_manifest()
        manifest["criteria"][0]["verification"]["shell"] = False
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "verification.shell")

    def test_rejects_incomplete_observable_contract(self):
        manifest = valid_manifest()
        del manifest["observable_contract"]["recovery"]
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "observable_contract.recovery")

    def test_accepts_non_git_source(self):
        manifest = valid_manifest()
        manifest["source"] = {"git_sha": None, "dirty": None}
        result = validate_standard(*documents(manifest))
        self.assertTrue(result["valid"], result["errors"])

    def test_rejects_missing_source_fields(self):
        manifest = valid_manifest()
        manifest["source"] = {}
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "source.git_sha")
        self.assert_error(result, "source.dirty")

    def test_rejects_short_git_sha(self):
        manifest = valid_manifest()
        manifest["source"]["git_sha"] = "abc123"
        result = validate_standard(*documents(manifest))
        self.assert_error(result, "source.git_sha")

    def test_cli_prints_json_and_returns_nonzero_for_error(self):
        map_text, answer_text = documents()
        answer_text = answer_text.replace('"value": true', '"value": false')
        with tempfile.TemporaryDirectory() as directory:
            map_path = Path(directory) / "map.md"
            key_path = Path(directory) / "answer-key.md"
            map_path.write_text(map_text, encoding="utf-8")
            key_path.write_text(answer_text, encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exit_code = main([str(map_path), str(key_path)])
        parsed = json.loads(output.getvalue())
        self.assertEqual(exit_code, 1)
        self.assertFalse(parsed["valid"])


if __name__ == "__main__":
    unittest.main()
