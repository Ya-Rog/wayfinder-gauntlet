import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PUBLIC_DOCS = (
    ROOT / "README.md",
    ROOT / "THIRD_PARTY_NOTICES.md",
    ROOT / "docs" / "architecture.md",
    ROOT / "docs" / "testing.md",
    ROOT / "docs" / "usage.md",
)


class PublicDocumentationTests(unittest.TestCase):
    def test_public_documents_exist_and_are_not_empty(self):
        for path in PUBLIC_DOCS:
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertTrue(path.is_file())
                self.assertGreater(path.stat().st_size, 200)

    def test_no_unfinished_markers(self):
        unfinished = re.compile(r"\b(?:TODO|TBD|FIXME)\b", re.IGNORECASE)
        for path in PUBLIC_DOCS:
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertIsNone(unfinished.search(path.read_text(encoding="utf-8")))

    def test_local_markdown_links_resolve(self):
        markdown_link = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
        for path in PUBLIC_DOCS:
            text = path.read_text(encoding="utf-8")
            for target in markdown_link.findall(text):
                target = target.strip().split("#", 1)[0]
                if not target or "://" in target or target.startswith("mailto:"):
                    continue
                with self.subTest(path=path.relative_to(ROOT), target=target):
                    self.assertTrue((path.parent / target).resolve().exists())

    def test_readme_has_required_sections(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        required = (
            "## Какую проблему мы решаем",
            "## Происхождение проекта",
            "## Как работает система",
            "## Установка",
            "## Быстрый запуск",
            "## Границы гарантий",
            "## Лицензия",
        )
        for heading in required:
            with self.subTest(heading=heading):
                self.assertIn(heading, readme)

    def test_usage_documents_all_invocation_forms(self):
        usage = (ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
        for invocation in (
            "$wayfinder-gauntlet:choose-development-mode",
            "$wayfinder-gauntlet:verified-development",
            "$wayfinder-gauntlet:wayfinder-mini",
            "$wayfinder-gauntlet:run-gauntlet",
            "$wayfinder-gauntlet:unlazy-parallel",
            "$wayfinder-gauntlet:sync-upstreams",
            "/skills",
        ):
            with self.subTest(invocation=invocation):
                self.assertIn(invocation, usage)

    def test_attribution_uses_upstream_copyright_line(self):
        notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("Copyright (c) 2026 mshumer", notices)
        self.assertNotIn("Copyright (c) 2026 Matt Shumer", notices)


if __name__ == "__main__":
    unittest.main()
