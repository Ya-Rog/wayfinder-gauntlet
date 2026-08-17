from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "gauntlet.py"
BEGIN = "<!-- WAYFINDER-MANIFEST:BEGIN -->"
END = "<!-- WAYFINDER-MANIFEST:END -->"


class GauntletCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="gauntlet-tests-")
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init")
        self.git("config", "user.name", "Test User")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / "seed.txt").write_text("начало\n", encoding="utf-8")
        (self.repo / "forbidden.txt").write_text("нельзя переносить\n", encoding="utf-8")
        self.write_standard()
        self.git("add", ".")
        self.git("commit", "-m", "Начальное состояние")
        self.baseline = self.git("rev-parse", "HEAD").stdout.strip()

    def tearDown(self) -> None:
        self.git("worktree", "prune", check=False)
        self.temporary.cleanup()

    def git(self, *args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(cwd or self.repo), *args], check=check,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace",
        )

    def cli(self, *args: str, ok: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(self.repo), *args],
            check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace",
        )
        if ok and result.returncode != 0:
            self.fail(f"CLI завершился ошибкой {result.returncode}: {result.stderr}\n{result.stdout}")
        if not ok and result.returncode == 0:
            self.fail(f"CLI неожиданно завершился успешно: {result.stdout}")
        return result

    def standard_manifest(self, verification: dict | None = None) -> dict:
        return {
            "schema_version": "1.0", "standard_id": "WF-GAUNTLET-001", "revision": "R-001",
            "confirmed": {"value": True, "revision": "R-001", "by": "Тест", "at": "2026-08-17T17:00:00+05:00"},
            "source": {"git_sha": None, "dirty": None},
            "observable_contract": {
                "public_input_or_action": "Запустить сценарий", "result_shape": "Файл result.txt",
                "failures": "Ненулевой код", "environment_platforms": "Windows, Linux и macOS",
                "constraints": "Без оболочки", "recovery": "Повторить на чистом дереве",
            },
            "decisions": [{"id": "D-001", "criterion_ids": ["C-001"]}],
            "criteria": [{
                "id": "C-001", "statement": "Результат наблюдаем", "decision_ids": ["D-001"],
                "verification": verification or {
                    "type": "automated_test",
                    "argv": [sys.executable, "-c", "from pathlib import Path; raise SystemExit(0 if Path('result.txt').is_file() else 1)"],
                    "procedure": "Проверить файл результата", "expected": "Код завершения 0",
                },
            }],
            "blocking_uncertainties": [],
        }

    def write_standard(self, manifest: dict | None = None) -> None:
        standard = self.repo / ".wayfinder"
        standard.mkdir(exist_ok=True)
        (standard / "map.md").write_text("# Карта\n\n### D-001 — Решение\n", encoding="utf-8")
        value = manifest or self.standard_manifest()
        (standard / "answer-key.md").write_text(
            "# Ключ\n\n### C-001 — Результат\n\n" + BEGIN + "\n```json\n"
            + json.dumps(value, ensure_ascii=False) + "\n```\n" + END + "\n", encoding="utf-8",
        )

    def write_plan(self, tasks: list[dict], criteria: list[dict] | None = None, tests: list[list[str]] | None = None) -> Path:
        plan = {
            "tests": tests if tests is not None else [[sys.executable, "-c", "print('ok')"]],
            "test_timeout_seconds": 30,
            "exclusions": ["Не публиковать результат"],
            "stop_conditions": ["Остановиться при изменении дерева тестом"],
            "criteria": criteria or [{"id": "C-001", "description": "Результат наблюдаем"}],
            "tasks": tasks,
        }
        path = self.root / "plan.json"
        path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        return path

    @staticmethod
    def task(task_id: str, *, depends_on: list[str] | None = None, allowed_paths: list[str] | None = None, criteria: list[str] | None = None) -> dict:
        return {
            "id": task_id, "description": f"Выполнить {task_id}", "depends_on": depends_on or [],
            "criteria": criteria or ["C-001"], "allowed_paths": allowed_paths or [f"{task_id}.txt"],
            "interface_ownership": [], "resource_ownership": [], "tests": [],
        }

    def manifest(self, run_id: str) -> dict:
        return json.loads((self.repo / ".gauntlet" / "runs" / run_id / "manifest.json").read_text(encoding="utf-8"))

    def prepare_candidate(self, run_id: str = "run", allowed: str = "result.txt") -> tuple[Path, str]:
        plan = self.write_plan([self.task("one", allowed_paths=[allowed])])
        self.cli("init", "--run-id", run_id, "--plan", str(plan))
        self.cli("prepare", "--run-id", run_id, "--task", "one", "--builder", "builder-1")
        worktree = Path(self.manifest(run_id)["tasks"][0]["worktree"])
        (worktree / allowed).write_text("готово\n", encoding="utf-8")
        self.git("add", allowed, cwd=worktree)
        self.git("commit", "-m", "Добавить результат", cwd=worktree)
        return worktree, self.git("rev-parse", "HEAD", cwd=worktree).stdout.strip()

    def test_rejects_invalid_or_unconfirmed_standard(self) -> None:
        manifest = self.standard_manifest(); manifest["confirmed"]["value"] = False
        self.write_standard(manifest)
        self.git("add", ".wayfinder/answer-key.md"); self.git("commit", "-m", "Неподтверждённый стандарт")
        result = self.cli("init", "--run-id", "invalid", "--plan", str(self.write_plan([self.task("one")])), ok=False)
        self.assertIn("невалиден", result.stderr)
        self.assertFalse((self.repo / ".gauntlet" / "runs" / "invalid" / "registry.lock").exists())

    def test_rejects_criteria_mismatch(self) -> None:
        plan = self.write_plan([self.task("one", criteria=["C-999"])], [{"id": "C-999", "description": "Чужой"}])
        self.assertIn("точно совпадать", self.cli("init", "--run-id", "mismatch", "--plan", str(plan), ok=False).stderr)

    def test_plan_cannot_replace_frozen_statement(self) -> None:
        plan = self.write_plan(
            [self.task("one")],
            [{"id": "C-001", "description": "Подменённая формулировка"}],
        )
        result = self.cli("init", "--run-id", "substitution", "--plan", str(plan), ok=False)
        self.assertIn("не совпадает с замороженным statement", result.stderr)

    def test_rejects_cycle_and_parallel_overlap(self) -> None:
        cycle = self.write_plan([self.task("a", depends_on=["b"]), self.task("b", depends_on=["a"])])
        self.assertIn("цикл", self.cli("init", "--run-id", "cycle", "--plan", str(cycle), ok=False).stderr.lower())
        overlap = self.write_plan([self.task("a", allowed_paths=["src/"]), self.task("b", allowed_paths=["src/a.py"])])
        self.assertIn("пересекающиеся", self.cli("init", "--run-id", "overlap", "--plan", str(overlap), ok=False).stderr)

    def test_rename_cannot_hide_forbidden_old_path(self) -> None:
        plan = self.write_plan([self.task("one", allowed_paths=["allowed.txt"])])
        self.cli("init", "--run-id", "rename", "--plan", str(plan)); self.cli("prepare", "--run-id", "rename", "--task", "one", "--builder", "builder")
        worktree = Path(self.manifest("rename")["tasks"][0]["worktree"])
        self.git("mv", "forbidden.txt", "allowed.txt", cwd=worktree); self.git("commit", "-m", "Переименовать", cwd=worktree)
        sha = self.git("rev-parse", "HEAD", cwd=worktree).stdout.strip()
        self.assertIn("forbidden.txt", self.cli("submit", "--run-id", "rename", "--task", "one", "--commit", sha, ok=False).stderr)

    def test_submit_rejects_staged_test_mutation(self) -> None:
        command = [sys.executable, "-c", "from pathlib import Path; import subprocess; Path('mutated.txt').write_text('x'); subprocess.run(['git','add','mutated.txt'], check=True)"]
        plan = self.write_plan([self.task("one", allowed_paths=["result.txt"])], tests=[command])
        self.cli("init", "--run-id", "mutation", "--plan", str(plan)); self.cli("prepare", "--run-id", "mutation", "--task", "one", "--builder", "builder")
        worktree = Path(self.manifest("mutation")["tasks"][0]["worktree"])
        (worktree / "result.txt").write_text("готово", encoding="utf-8"); self.git("add", "result.txt", cwd=worktree); self.git("commit", "-m", "Кандидат", cwd=worktree)
        sha = self.git("rev-parse", "HEAD", cwd=worktree).stdout.strip()
        self.assertIn("изменили индекс", self.cli("submit", "--run-id", "mutation", "--task", "one", "--commit", sha, ok=False).stderr)

    def test_integrate_never_commits_staged_test_mutation(self) -> None:
        code = (
            "import subprocess; from pathlib import Path; "
            "branch=subprocess.run(['git','branch','--show-current'],text=True,capture_output=True,check=True).stdout; "
            "(Path('staged-by-test.txt').write_text('x'), subprocess.run(['git','add','staged-by-test.txt'],check=True)) "
            "if branch.startswith('integration/') else None"
        )
        plan = self.write_plan([self.task("one", allowed_paths=["result.txt"])], tests=[[sys.executable, "-c", code]])
        self.cli("init", "--run-id", "integration-mutation", "--plan", str(plan))
        self.cli("prepare", "--run-id", "integration-mutation", "--task", "one", "--builder", "builder")
        worktree = Path(self.manifest("integration-mutation")["tasks"][0]["worktree"])
        (worktree / "result.txt").write_text("готово\n", encoding="utf-8")
        self.git("add", "result.txt", cwd=worktree); self.git("commit", "-m", "Кандидат", cwd=worktree)
        sha = self.git("rev-parse", "HEAD", cwd=worktree).stdout.strip()
        self.cli("submit", "--run-id", "integration-mutation", "--task", "one", "--commit", sha)
        self.cli("review-record", "--run-id", "integration-mutation", "--task", "one", "--reviewer", "critic", "--critic-session", "integration-review", "--verdict", "pass")
        self.cli("accept", "--run-id", "integration-mutation", "--task", "one")
        result = self.cli("integrate", "--run-id", "integration-mutation", "--task", "one", "--integrator", "integrator", ok=False)
        self.assertIn("изменили индекс", result.stderr)
        self.assertNotEqual(self.git("show-ref", "--verify", "--quiet", "refs/heads/integration/integration-mutation", check=False).returncode, 1)
        branch_head = self.git("rev-parse", "integration/integration-mutation").stdout.strip()
        self.assertEqual(branch_head, self.baseline)

    def test_integrator_must_be_independent_from_builders_and_reviewers(self) -> None:
        _, sha = self.prepare_candidate("roles-builder")
        self.cli("submit", "--run-id", "roles-builder", "--task", "one", "--commit", sha)
        self.cli("review-record", "--run-id", "roles-builder", "--task", "one", "--reviewer", "critic", "--critic-session", "roles-review-1", "--verdict", "pass")
        self.cli("accept", "--run-id", "roles-builder", "--task", "one")
        builder_result = self.cli("integrate", "--run-id", "roles-builder", "--task", "one", "--integrator", "builder-1", ok=False)
        self.assertIn("отличаться от всех создателей и критиков", builder_result.stderr)

        _, sha = self.prepare_candidate("roles-reviewer")
        self.cli("submit", "--run-id", "roles-reviewer", "--task", "one", "--commit", sha)
        self.cli("review-record", "--run-id", "roles-reviewer", "--task", "one", "--reviewer", "critic", "--critic-session", "roles-review-2", "--verdict", "pass")
        self.cli("accept", "--run-id", "roles-reviewer", "--task", "one")
        reviewer_result = self.cli("integrate", "--run-id", "roles-reviewer", "--task", "one", "--integrator", "critic", ok=False)
        self.assertIn("отличаться от всех создателей и критиков", reviewer_result.stderr)

    def test_candidate_change_after_accept_blocks_integration(self) -> None:
        worktree, sha = self.prepare_candidate("candidate-moved")
        self.cli("submit", "--run-id", "candidate-moved", "--task", "one", "--commit", sha)
        self.cli("review-record", "--run-id", "candidate-moved", "--task", "one", "--reviewer", "critic", "--critic-session", "candidate-review", "--verdict", "pass")
        self.cli("accept", "--run-id", "candidate-moved", "--task", "one")
        (worktree / "result.txt").write_text("изменено после принятия\n", encoding="utf-8")
        self.git("add", "result.txt", cwd=worktree)
        self.git("commit", "-m", "Изменить принятого кандидата", cwd=worktree)
        result = self.cli("integrate", "--run-id", "candidate-moved", "--task", "one", "--integrator", "integrator", ok=False)
        self.assertIn("изменился после принятия", result.stderr)

    def test_assignment_and_review_packet_are_machine_readable(self) -> None:
        _, sha = self.prepare_candidate("packet")
        assignment = json.loads(self.cli("assignment", "--run-id", "packet", "--task", "one").stdout)
        self.assertTrue(Path(assignment["worktree"]).is_absolute()); self.assertIn("task_base_sha", assignment); self.assertIn("verification", assignment["criteria"][0])
        self.assertEqual(assignment["criteria"][0]["statement"], "Результат наблюдаем")
        self.assertEqual(assignment["criteria"][0]["description"], assignment["criteria"][0]["statement"])
        self.cli("submit", "--run-id", "packet", "--task", "one", "--commit", sha)
        packet = json.loads(self.cli("review-packet", "--run-id", "packet", "--task", "one").stdout)
        self.assertEqual(packet["candidate_sha"], sha); self.assertIn("готово", packet["diff"]); self.assertNotIn("builder", json.dumps(packet))
        self.assertEqual(packet["criteria"][0]["statement"], "Результат наблюдаем")

    def advance_to_integrated(self, run_id: str, sha: str, review_session: str = "review-1") -> None:
        self.cli("submit", "--run-id", run_id, "--task", "one", "--commit", sha)
        self.cli("review-record", "--run-id", run_id, "--task", "one", "--reviewer", "critic", "--critic-session", review_session, "--verdict", "pass")
        self.cli("accept", "--run-id", run_id, "--task", "one")
        self.cli("integrate", "--run-id", run_id, "--task", "one", "--integrator", "integrator")

    def test_free_text_is_not_evidence_and_session_cannot_repeat(self) -> None:
        _, sha = self.prepare_candidate("evidence"); self.advance_to_integrated("evidence", sha, "session-1")
        fake = self.cli("evidence-record", "--run-id", "evidence", "--criterion", "C-001", "--recorded-by", "critic", "--critic-session", "session-2", "--summary", "Поверь мне", "--reference", "текст", ok=False)
        self.assertNotEqual(fake.returncode, 0)
        repeated = self.cli("evidence-record", "--run-id", "evidence", "--criterion", "C-001", "--recorded-by", "critic", "--critic-session", "session-1", ok=False)
        self.assertIn("уже использовался", repeated.stderr)
        padded = self.cli("evidence-record", "--run-id", "evidence", "--criterion", "C-001", "--recorded-by", "critic", "--critic-session", " session-1 ", ok=False)
        self.assertIn("уже использовался", padded.stderr)

    def test_final_critic_is_independent_from_integrator_and_builders(self) -> None:
        _, sha = self.prepare_candidate("final-roles")
        self.advance_to_integrated("final-roles", sha, "task-review")
        integrator = self.cli(
            "evidence-record", "--run-id", "final-roles", "--criterion", "C-001",
            "--recorded-by", "integrator", "--critic-session", "final-integrator", ok=False,
        )
        self.assertIn("отличаться от интегратора и всех создателей", integrator.stderr)
        builder = self.cli(
            "evidence-record", "--run-id", "final-roles", "--criterion", "C-001",
            "--recorded-by", "builder-1", "--critic-session", "final-builder", ok=False,
        )
        self.assertIn("отличаться от интегратора и всех создателей", builder.stderr)
        evidence = json.loads(self.cli(
            "evidence-record", "--run-id", "final-roles", "--criterion", "C-001",
            "--recorded-by", "critic", "--critic-session", "fresh-final-critic",
        ).stdout)
        self.assertEqual(evidence["recorded_by"], "critic")
        self.assertTrue(evidence["valid"])

    def test_manual_evidence_requires_real_artifact(self) -> None:
        self.write_standard(self.standard_manifest({"type": "artifact_inspection", "procedure": "Осмотреть", "expected": "Файл существует"}))
        self.git("add", ".wayfinder/answer-key.md"); self.git("commit", "-m", "Ручной критерий")
        _, sha = self.prepare_candidate("artifact"); self.advance_to_integrated("artifact", sha, "review-a")
        missing = self.cli("evidence-record", "--run-id", "artifact", "--criterion", "C-001", "--recorded-by", "critic", "--critic-session", "artifact-a", ok=False)
        self.assertIn("--artifact", missing.stderr)
        outside = self.cli("evidence-record", "--run-id", "artifact", "--criterion", "C-001", "--recorded-by", "critic", "--critic-session", "artifact-b", "--artifact", "../seed.txt", ok=False)
        self.assertIn("Опасный", outside.stderr)
        evidence = json.loads(self.cli("evidence-record", "--run-id", "artifact", "--criterion", "C-001", "--recorded-by", "critic", "--critic-session", "artifact-c", "--artifact", "result.txt").stdout)
        self.assertTrue(evidence["valid"]); self.assertEqual(len(evidence["artifact"]["sha256"]), 64)

    def test_registry_lock_blocks_writer_but_not_status(self) -> None:
        plan = self.write_plan([self.task("one")]); self.cli("init", "--run-id", "locked", "--plan", str(plan))
        lock = self.repo / ".gauntlet" / "runs" / "locked" / "registry.lock"; lock.write_text("занято", encoding="utf-8")
        self.assertIn("уже изменяется", self.cli("prepare", "--run-id", "locked", "--task", "one", "--builder", "b", ok=False).stderr)
        self.cli("status", "--run-id", "locked")

    def test_successful_lifecycle_leaves_main_untouched(self) -> None:
        _, sha = self.prepare_candidate("success"); self.advance_to_integrated("success", sha, "review-success")
        evidence = json.loads(self.cli("evidence-record", "--run-id", "success", "--criterion", "C-001", "--recorded-by", "critic-final", "--critic-session", "evidence-success").stdout)
        self.assertTrue(evidence["valid"]); self.assertEqual(evidence["execution"]["returncode"], 0)
        final_data = json.loads(self.cli("finalize", "--run-id", "success").stdout)
        self.assertEqual(final_data["state"], "awaiting_human_approval"); self.assertFalse(final_data["main_merged"])
        self.assertEqual(self.git("rev-parse", "HEAD").stdout.strip(), self.baseline); self.assertFalse((self.repo / "result.txt").exists())
        self.assertEqual(self.git("show", "integration/success:result.txt").stdout, "готово\n")


if __name__ == "__main__":
    unittest.main()
