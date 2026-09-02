import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
EXPECTED_SKILLS = {
    "wayfinder-mini",
    "run-gauntlet",
    "unlazy-parallel",
    "check-source-updates",
}
HEAVY_SKILLS = {"wayfinder-mini", "run-gauntlet", "unlazy-parallel"}


def frontmatter_name(path: Path) -> str:
    text = path.read_text(encoding="utf-8-sig")
    match = re.search(r"(?m)^name:\s*([^\r\n]+)$", text)
    if not match:
        raise AssertionError(f"Нет имени в {path}")
    return match.group(1).strip().strip('"')


class PluginRoutingTests(unittest.TestCase):
    def test_manifest_exposes_only_expected_skills_directory(self):
        manifest = json.loads(
            (ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["name"], "wayfinder-gauntlet")
        self.assertEqual(manifest["skills"], "./skills/")
        actual = {path.name for path in SKILLS.iterdir() if path.is_dir()}
        self.assertEqual(actual, EXPECTED_SKILLS)
        self.assertNotIn("wayfinder", actual)
        self.assertNotIn("wayfinder-clarify", actual)

    def test_skill_names_match_their_directories(self):
        for name in EXPECTED_SKILLS:
            with self.subTest(skill=name):
                self.assertEqual(frontmatter_name(SKILLS / name / "SKILL.md"), name)

    def test_all_modes_require_explicit_invocation(self):
        for name in EXPECTED_SKILLS:
            with self.subTest(skill=name):
                config = (SKILLS / name / "agents" / "openai.yaml").read_text(
                    encoding="utf-8"
                )
                self.assertIn("allow_implicit_invocation: false", config)
    def test_upstream_sync_is_maintenance_not_execution_route(self):
        skill = (SKILLS / "check-source-updates" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("ничего не записывает", skill)
        self.assertIn("Автоматическое слияние", skill)

    def test_mini_routes_before_interview_and_locks_executor(self):
        skill = (SKILLS / "wayfinder-mini" / "SKILL.md").read_text(encoding="utf-8")
        for invocation in ("$grill-me", "$research", "$wayfinder"):
            self.assertIn(invocation, skill)
        self.assertIn("До обследования и первого вопроса", skill)
        self.assertIn("contract_sha256", skill)
        self.assertIn("одну рекомендуемую развилку", skill)
        self.assertIn("не переключать живой запуск", skill)

    def test_mini_accepts_natural_confirmation_after_exact_summary(self):
        skill = (SKILLS / "wayfinder-mini" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("непосредственный", skill)
        self.assertIn("перепечатывал", skill)

    def test_mini_is_compact_by_output_not_by_implementation_size(self):
        skill = (SKILLS / "wayfinder-mini" / "SKILL.md").read_text(encoding="utf-8")
        schema = (SKILLS / "wayfinder-mini" / "references" / "standard-schema.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for text in (skill, schema, readme):
            self.assertIn("крупн", text)
            self.assertIn("контракт", text)
        self.assertIn("внешн", skill)
        self.assertNotIn("односеансовым постановочным", schema)
        self.assertNotIn("односеансовая двухфайловая", readme)

    def test_mini_blocks_open_questions_and_covers_recovery_surface(self):
        skill = (SKILLS / "wayfinder-mini" / "SKILL.md").read_text(encoding="utf-8")
        for fragment in (
            "нерешённый вопрос", "отмену", "повторные действия", "жизненный цикл данных",
            "восстановление", "ограничения", "признаки",
        ):
            self.assertIn(fragment, skill)

    def test_unlazy_is_not_a_hidden_gauntlet_backend(self):
        skill = (SKILLS / "unlazy-parallel" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("Gauntlet backend", skill)
        self.assertFalse(
            (SKILLS / "unlazy-parallel" / "references" / "wayfinder-gauntlet.md").exists()
        )

    def test_gauntlet_requires_bundled_mini_validator(self):
        source = (
            SKILLS / "run-gauntlet" / "scripts" / "gauntlet.py"
        ).read_text(encoding="utf-8")
        self.assertIn('skills_root / "wayfinder-mini"', source)
        self.assertNotIn('skills_root / "wayfinder-clarify"', source)

    def test_ci_covers_every_local_execution_and_maintenance_suite(self):
        workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(
            encoding="utf-8"
        )
        for fragment in (
            "skills/wayfinder-mini/tests",
            "skills/run-gauntlet/tests",
            "skills/check-source-updates/tests",
            "npm --prefix skills/unlazy-parallel test",
            "unittest discover -s tests",
        ):
            self.assertIn(fragment, workflow)
        self.assertNotIn("skills/wayfinder-clarify", workflow)

    def test_public_commands_use_plugin_namespace(self):
        files = [
            ROOT / "README.md",
            ROOT / "docs" / "usage.md",
        ]
        short_names = (
            "wayfinder-mini", "run-gauntlet", "unlazy-parallel", "check-source-updates",
        )
        for path in files:
            text = path.read_text(encoding="utf-8")
            for name in short_names:
                self.assertNotIn(f"${name}", text, str(path))


if __name__ == "__main__":
    unittest.main()
