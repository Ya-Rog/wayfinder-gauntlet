from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SKILL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_DIR.parents[1]
SCRIPT = SKILL_DIR / "scripts" / "check_upstreams.py"
LOCK = REPO_ROOT / "upstreams.lock.json"

SPEC = importlib.util.spec_from_file_location("check_upstreams", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40


def lock_payload() -> dict:
    return {
        "schema_version": 1,
        "baseline_observed_at": "2026-08-24",
        "sources": [
            {
                "id": "wayfinder",
                "display_name": "Wayfinder",
                "repository_url": "https://github.com/example/wayfinder.git",
                "branch": "main",
                "baseline_commit": SHA_A,
                "relationship": "semantic-port",
                "tracked_paths": ["skills/wayfinder"],
                "local_targets": ["skills/wayfinder-mini"],
                "lineage": [{"path": "skills/wayfinder", "source_revision": SHA_A}],
                "notice_or_license": "THIRD_PARTY_NOTICES.md",
                "invariants": ["Мини остаётся нейтральным"],
            },
            {
                "id": "gauntlet",
                "display_name": "Gauntlet",
                "repository_url": "https://github.com/example/gauntlet.git",
                "branch": "main",
                "baseline_commit": SHA_B,
                "relationship": "conceptual-derivative",
                "tracked_paths": ["prompt.md"],
                "local_targets": ["skills/run-gauntlet"],
                "lineage": [{"path": "prompt.md", "source_revision": SHA_B}],
                "notice_or_license": "THIRD_PARTY_NOTICES.md",
                "invariants": ["Критерии сохраняются точно"],
            },
            {
                "id": "unlazy",
                "display_name": "Unlazy",
                "repository_url": "https://github.com/example/unlazy.git",
                "branch": "main",
                "baseline_commit": SHA_C,
                "relationship": "modified-code",
                "tracked_paths": ["SKILL.md", "scripts"],
                "local_targets": ["skills/unlazy-parallel"],
                "lineage": [{"path": ".", "source_revision": SHA_C}],
                "notice_or_license": "THIRD_PARTY_NOTICES.md",
                "invariants": ["Адаптер отделён от ядра"],
            },
        ],
    }


class CheckUpstreamsTests(unittest.TestCase):
    def write_json(self, directory: Path, name: str, payload: object) -> Path:
        path = directory / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def run_cli(self, lock: Path, heads: Path, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--lock", str(lock), "--heads", str(heads), *extra],
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )

    def test_all_current_returns_zero_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            lock = self.write_json(directory, "lock.json", lock_payload())
            heads = self.write_json(
                directory,
                "heads.json",
                {"wayfinder": SHA_A, "gauntlet": SHA_B, "unlazy": SHA_C},
            )
            completed = self.run_cli(lock, heads)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Итог: обновлений 0, ошибок 0", completed.stdout)
        self.assertIn("новых upstream-коммитов после просмотренной точки нет", completed.stdout)
        self.assertNotIn("актуален", completed.stdout)

    def test_update_returns_two_and_json_names_changed_source(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            lock = self.write_json(directory, "lock.json", lock_payload())
            heads = self.write_json(
                directory,
                "heads.json",
                {"wayfinder": "d" * 40, "gauntlet": SHA_B, "unlazy": SHA_C},
            )
            completed = self.run_cli(lock, heads, "--json")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual(report["summary"], {"current": 2, "updates": 1, "errors": 0})
        self.assertFalse(report["mutation_performed"])
        changed = [item for item in report["results"] if item["status"] == "update"]
        self.assertEqual(changed[0]["id"], "wayfinder")

    def test_missing_fixture_head_is_partial_error(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            lock = self.write_json(directory, "lock.json", lock_payload())
            heads = self.write_json(
                directory, "heads.json", {"wayfinder": SHA_A, "gauntlet": SHA_B}
            )
            completed = self.run_cli(lock, heads)
        self.assertEqual(completed.returncode, 3)
        self.assertIn("нет тестового SHA для unlazy", completed.stdout)
        self.assertIn("ошибок 1", completed.stdout)

    def test_check_is_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            lock = self.write_json(directory, "lock.json", lock_payload())
            heads = self.write_json(
                directory,
                "heads.json",
                {"wayfinder": SHA_A, "gauntlet": SHA_B, "unlazy": SHA_C},
            )
            before = hashlib.sha256(lock.read_bytes()).hexdigest()
            completed = self.run_cli(lock, heads)
            after = hashlib.sha256(lock.read_bytes()).hexdigest()
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(before, after)

    def test_duplicate_source_is_rejected(self) -> None:
        payload = lock_payload()
        payload["sources"].append(payload["sources"][0].copy())
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            lock = self.write_json(directory, "lock.json", payload)
            heads = self.write_json(directory, "heads.json", {})
            completed = self.run_cli(lock, heads)
        self.assertEqual(completed.returncode, 3)
        self.assertIn("повторяющийся id", completed.stderr)

    def test_unsafe_branch_is_rejected_before_git(self) -> None:
        payload = lock_payload()
        payload["sources"][0]["branch"] = "--upload-pack=bad"
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            lock = self.write_json(directory, "lock.json", payload)
            heads = self.write_json(directory, "heads.json", {})
            completed = self.run_cli(lock, heads)
        self.assertEqual(completed.returncode, 3)
        self.assertIn("недопустимое имя ветки", completed.stderr)

    def test_git_is_invoked_without_shell_and_exact_ref_is_parsed(self) -> None:
        source = MODULE.Source(
            source_id="wayfinder",
            display_name="Wayfinder",
            repository_url="https://github.com/example/skills.git",
            branch="main",
            baseline_commit=SHA_A,
            relationship="semantic-port",
            tracked_paths=("skills/wayfinder",),
            local_targets=("skills/wayfinder-mini",),
            lineage=(("skills/wayfinder", SHA_A),),
            notice_or_license="THIRD_PARTY_NOTICES.md",
            invariants=("Мини остаётся нейтральным",),
        )
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=f"{SHA_A}\trefs/heads/main\n", stderr=""
        )
        with patch.object(MODULE.subprocess, "run", return_value=completed) as run:
            remote = MODULE.fetch_remote_head(source)
        self.assertEqual(remote, SHA_A)
        args, kwargs = run.call_args
        self.assertEqual(
            args[0],
            [
                "git",
                "ls-remote",
                "--exit-code",
                "https://github.com/example/skills.git",
                "refs/heads/main",
            ],
        )
        self.assertNotIn("shell", kwargs)

    def test_repository_lock_tracks_exact_three_sources_and_notice_url(self) -> None:
        raw = json.loads(LOCK.read_text(encoding="utf-8"))
        by_id = {item["id"]: item for item in raw["sources"]}
        self.assertEqual(set(by_id), {"wayfinder", "gauntlet", "unlazy"})
        self.assertEqual(
            by_id["unlazy"]["repository_url"],
            "https://github.com/Leonxlnx/unlazy.git",
        )
        for item in by_id.values():
            self.assertRegex(item["baseline_commit"], r"^[0-9a-f]{40}$")
            self.assertTrue(item["local_targets"])
            self.assertTrue(item["lineage"])
            self.assertEqual(item["notice_or_license"], "THIRD_PARTY_NOTICES.md")
            self.assertTrue(item["invariants"])

    def test_incomplete_update_passport_is_rejected(self) -> None:
        payload = lock_payload()
        del payload["sources"][0]["invariants"]
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            lock = self.write_json(directory, "lock.json", payload)
            heads = self.write_json(directory, "heads.json", {})
            completed = self.run_cli(lock, heads)
        self.assertEqual(completed.returncode, 3)
        self.assertIn("неполный паспорт", completed.stderr)

    def test_invalid_lineage_revision_is_rejected(self) -> None:
        payload = lock_payload()
        payload["sources"][0]["lineage"][0]["source_revision"] = "short"
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            lock = self.write_json(directory, "lock.json", payload)
            heads = self.write_json(directory, "heads.json", {})
            completed = self.run_cli(lock, heads)
        self.assertEqual(completed.returncode, 3)
        self.assertIn("source_revision должен быть полным SHA", completed.stderr)

    def test_unsafe_notice_path_is_rejected(self) -> None:
        payload = lock_payload()
        payload["sources"][0]["notice_or_license"] = "../чужой-файл"
        with tempfile.TemporaryDirectory() as raw_dir:
            directory = Path(raw_dir)
            lock = self.write_json(directory, "lock.json", payload)
            heads = self.write_json(directory, "heads.json", {})
            completed = self.run_cli(lock, heads)
        self.assertEqual(completed.returncode, 3)
        self.assertIn("безопасным относительным путём", completed.stderr)

    def test_no_apply_mode_exists(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "--apply"],
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("unrecognized arguments: --apply", completed.stderr)


if __name__ == "__main__":
    unittest.main()
