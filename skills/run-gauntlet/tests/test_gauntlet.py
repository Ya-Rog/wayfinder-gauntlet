from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "gauntlet.py"


class GauntletCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="gauntlet-tests-")
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init")
        self.git("config", "user.name", "Test User")
        self.git("config", "user.email", "test@example.invalid")
        standard = self.repo / ".wayfinder"
        standard.mkdir()
        (standard / "map.md").write_text("# Карта\n\nПодтверждено.\n", encoding="utf-8")
        (standard / "answer-key.md").write_text("# Ключ\n\n- C-1\n", encoding="utf-8")
        (self.repo / "seed.txt").write_text("начало\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "Начальное состояние")
        self.baseline = self.git("rev-parse", "HEAD").stdout.strip()

    def tearDown(self) -> None:
        # Сначала удалить административные записи worktree, затем временный каталог.
        self.git("worktree", "prune", check=False)
        self.temporary.cleanup()

    def git(self, *args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(cwd or self.repo), *args],
            check=check,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def cli(self, *args: str, ok: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(self.repo), *args],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if ok and result.returncode != 0:
            self.fail(f"CLI завершился ошибкой {result.returncode}: {result.stderr}\n{result.stdout}")
        if not ok and result.returncode == 0:
            self.fail(f"CLI неожиданно завершился успешно: {result.stdout}")
        return result

    def write_plan(self, tasks: list[dict], criteria: list[dict] | None = None) -> Path:
        plan = {
            "tests": [[sys.executable, "-c", "print('ok')"]],
            "test_timeout_seconds": 30,
            "criteria": criteria or [{"id": "C-1", "description": "Результат наблюдаем"}],
            "tasks": tasks,
        }
        path = self.root / "plan.json"
        path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        return path

    @staticmethod
    def task(
        task_id: str,
        *,
        depends_on: list[str] | None = None,
        allowed_paths: list[str] | None = None,
        criteria: list[str] | None = None,
    ) -> dict:
        return {
            "id": task_id,
            "description": f"Выполнить {task_id}",
            "depends_on": depends_on or [],
            "criteria": criteria or ["C-1"],
            "allowed_paths": allowed_paths or [f"{task_id}.txt"],
            "interface_ownership": [],
            "resource_ownership": [],
            "tests": [],
        }

    def manifest(self, run_id: str) -> dict:
        path = self.repo / ".gauntlet" / "runs" / run_id / "manifest.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_rejects_cycle(self) -> None:
        plan = self.write_plan(
            [
                self.task("a", depends_on=["b"]),
                self.task("b", depends_on=["a"]),
            ]
        )
        result = self.cli("init", "--run-id", "cycle", "--plan", str(plan), ok=False)
        self.assertIn("цикл", result.stderr.lower())

    def test_rejects_parallel_path_overlap(self) -> None:
        plan = self.write_plan(
            [
                self.task("a", allowed_paths=["src/"]),
                self.task("b", allowed_paths=["src/module.py"]),
            ]
        )
        result = self.cli("init", "--run-id", "overlap", "--plan", str(plan), ok=False)
        self.assertIn("пересекающиеся пути", result.stderr)

    def test_detects_damaged_standard(self) -> None:
        plan = self.write_plan([self.task("one")])
        self.cli("init", "--run-id", "damage", "--plan", str(plan))
        (self.repo / ".wayfinder" / "map.md").write_text("изменено\n", encoding="utf-8")
        result = self.cli("status", "--run-id", "damage", ok=False)
        self.assertIn("стандарт", result.stderr.lower())

    def test_rejects_diff_outside_allowed_paths(self) -> None:
        plan = self.write_plan([self.task("one", allowed_paths=["allowed.txt"])])
        self.cli("init", "--run-id", "escape", "--plan", str(plan))
        self.cli("prepare", "--run-id", "escape", "--task", "one", "--builder", "builder-1")
        worktree = Path(self.manifest("escape")["tasks"][0]["worktree"])
        (worktree / "allowed.txt").write_text("можно\n", encoding="utf-8")
        (worktree / "forbidden.txt").write_text("нельзя\n", encoding="utf-8")
        self.git("add", ".", cwd=worktree)
        self.git("commit", "-m", "Изменить два пути", cwd=worktree)
        sha = self.git("rev-parse", "HEAD", cwd=worktree).stdout.strip()
        result = self.cli(
            "submit", "--run-id", "escape", "--task", "one", "--commit", sha, ok=False
        )
        self.assertIn("разрешённые пути", result.stderr)

    def test_successful_lifecycle_leaves_main_untouched(self) -> None:
        plan = self.write_plan([self.task("one", allowed_paths=["result.txt"])])
        self.cli("init", "--run-id", "success", "--plan", str(plan))
        self.cli("prepare", "--run-id", "success", "--task", "one", "--builder", "builder-1")
        worktree = Path(self.manifest("success")["tasks"][0]["worktree"])
        (worktree / "result.txt").write_text("готово\n", encoding="utf-8")
        self.git("add", "result.txt", cwd=worktree)
        self.git("commit", "-m", "Добавить результат", cwd=worktree)
        sha = self.git("rev-parse", "HEAD", cwd=worktree).stdout.strip()

        self.cli("submit", "--run-id", "success", "--task", "one", "--commit", sha)
        self.cli(
            "review-record",
            "--run-id",
            "success",
            "--task",
            "one",
            "--reviewer",
            "critic-1",
            "--critic-session",
            "fresh-critic-1",
            "--verdict",
            "pass",
        )
        self.cli("accept", "--run-id", "success", "--task", "one")
        self.cli(
            "integrate",
            "--run-id",
            "success",
            "--task",
            "one",
            "--integrator",
            "integrator-1",
        )
        self.cli(
            "evidence-record",
            "--run-id",
            "success",
            "--criterion",
            "C-1",
            "--kind",
            "test",
            "--summary",
            "Файл результата существует",
            "--reference",
            "Проверено в интеграционном рабочем дереве",
            "--recorded-by",
            "critic-final",
        )
        final = self.cli("finalize", "--run-id", "success")
        final_data = json.loads(final.stdout)

        self.assertEqual(final_data["state"], "awaiting_human_approval")
        self.assertFalse(final_data["main_merged"])
        self.assertEqual(self.git("rev-parse", "HEAD").stdout.strip(), self.baseline)
        self.assertFalse((self.repo / "result.txt").exists())
        shown = self.git("show", "integration/success:result.txt").stdout
        self.assertEqual(shown, "готово\n")
        self.assertEqual(self.manifest("success")["final_sha"], final_data["sha"])


if __name__ == "__main__":
    unittest.main()
