import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
EXPECTED_SKILLS = {
    "choose-development-mode",
    "verified-development",
    "wayfinder-mini",
    "run-gauntlet",
    "unlazy-parallel",
    "sync-upstreams",
}
HEAVY_SKILLS = {"wayfinder-mini", "run-gauntlet", "unlazy-parallel"}
DEVELOPMENT_ROUTES = EXPECTED_SKILLS - {"choose-development-mode", "sync-upstreams"}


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

    def test_heavy_modes_require_explicit_invocation(self):
        for name in HEAVY_SKILLS:
            with self.subTest(skill=name):
                config = (SKILLS / name / "agents" / "openai.yaml").read_text(
                    encoding="utf-8"
                )
                self.assertIn("allow_implicit_invocation: false", config)
        router = (
            SKILLS / "choose-development-mode" / "agents" / "openai.yaml"
        ).read_text(encoding="utf-8")
        self.assertIn("allow_implicit_invocation: true", router)

    def test_router_covers_every_available_route(self):
        router = (SKILLS / "choose-development-mode" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        comparison = (
            SKILLS
            / "choose-development-mode"
            / "references"
            / "mode-comparison.md"
        ).read_text(encoding="utf-8")
        for name in DEVELOPMENT_ROUTES:
            with self.subTest(skill=name):
                self.assertIn(f"$wayfinder-gauntlet:{name}", router + comparison)

    def test_upstream_sync_is_maintenance_not_execution_route(self):
        skill = (SKILLS / "sync-upstreams" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("ничего не записывает", skill)
        self.assertIn("Автоматическое слияние", skill)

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
            "skills/sync-upstreams/tests",
            "npm --prefix skills/unlazy-parallel test",
            "unittest discover -s tests",
        ):
            self.assertIn(fragment, workflow)
        self.assertNotIn("skills/wayfinder-clarify", workflow)

    def test_public_commands_use_plugin_namespace(self):
        files = [
            ROOT / "README.md",
            ROOT / "docs" / "usage.md",
            SKILLS / "choose-development-mode" / "SKILL.md",
            SKILLS / "choose-development-mode" / "references" / "mode-comparison.md",
            SKILLS / "verified-development" / "SKILL.md",
        ]
        short_names = (
            "choose-development-mode", "verified-development", "wayfinder-mini",
            "run-gauntlet", "unlazy-parallel", "sync-upstreams",
        )
        for path in files:
            text = path.read_text(encoding="utf-8")
            for name in short_names:
                self.assertNotIn(f"${name}", text, str(path))


if __name__ == "__main__":
    unittest.main()
