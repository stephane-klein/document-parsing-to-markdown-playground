"""Tests of the split into sections. No PDF and no model call."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from page_sections import write_sections  # noqa: E402

HEAD = "---\ntitle: Un livre\nlanguage: fr\n---\n\n# Un livre\n\n"


def split(body, **options):
    files, report = write_sections(HEAD + body + "\n", **options)
    return list(files.values()), list(files), report


class SectionTest(unittest.TestCase):
    def test_notes_start_at_one_in_each_file(self):
        files, names, report = split(
            "## Un\n\nTexte[^1].\n\n## Deux\n\nTexte[^2] et suite[^3].\n\n"
            "[^1]: A.\n\n[^2]: B.\n\n    Suite de B.\n\n[^3]: C."
        )
        self.assertEqual(names, ["01-un.md", "02-deux.md"])
        self.assertTrue(files[0].endswith("# Un\n\nTexte[^1].\n\n[^1]: A.\n"))
        self.assertTrue(
            files[1].endswith(
                "# Deux\n\nTexte[^1] et suite[^2].\n\n"
                "[^1]: B.\n\n    Suite de B.\n\n[^2]: C.\n"
            )
        )
        self.assertEqual(report["files"][1]["notes"], {"1": "2", "2": "3"})

    def test_note_called_in_a_heading(self):
        files, names, _ = split("## Un\n\nA.\n\n## Deux[^1]\n\nB.\n\n[^1]: Note.")
        self.assertEqual(names[1], "02-deux.md")
        self.assertIn("title: Deux\n", files[1])
        self.assertIn("# Deux[^1]\n\nB.\n\n[^1]: Note.", files[1])

    def test_frontmatter_and_images(self):
        files, _, _ = split("## Un : deux\n\n![](images/page-0001.png)")
        self.assertEqual(
            files[0],
            "---\ntitle: 'Un : deux'\nbook_title: Un livre\norder: 1\n"
            "language: fr\n---\n\n# Un : deux\n\n![](../images/page-0001.png)\n",
        )

    def test_text_before_the_first_heading(self):
        files, names, _ = split("Un texte.\n\n## Un\n\nA.")
        self.assertEqual(names, ["01-un-livre.md", "02-un.md"])
        self.assertIn("# Un livre\n\nUn texte.", files[0])

    def test_long_section(self):
        files, names, _ = split(
            "## Un\n\nTexte long du début.\n\n### A\n\nTexte.\n\n#### B\n\nFin.",
            max_words=5,
        )
        self.assertEqual(names, ["01-un.md", "02-a.md"])
        self.assertIn("part: Un\n", files[1])
        self.assertIn("# A\n\nTexte.\n\n## B\n\nFin.", files[1])

    def test_heading_without_text(self):
        files, names, _ = split("## Partie\n\n## Un\n\nTexte.")
        self.assertEqual(names, ["01-partie-un.md"])
        self.assertIn("# Partie - Un\n\nTexte.", files[0])

    def test_notes_without_call(self):
        headings = [{"page": 1, "text": "Un"}, {"page": 5, "text": "Deux"}]
        body = "## Un\n\nTexte[^1].\n\n## Deux\n\nB.\n\n[^1]: A.\n\n"
        files, _, _ = split(body + "[^p6-1]: Bas de page.", headings=headings)
        self.assertIn("[^p6-1]: Bas de page.", files[1])
        # An endnote follows the call of the closest number.
        pairs = [{"call_page": 2, "note_page": 90, "note_label": "36"}]
        files, _, _ = split(
            body + "[^p90-37]: Fin.", headings=headings, note_pairs=pairs
        )
        self.assertIn("[^p90-37]: Fin.", files[0])

    def test_distant_reference(self):
        body = (
            "## Un\n\nTexte[^1].\n\n## Deux\n\nTexte[^2].\n\n"
            "[^1]: J. Schumpeter, *Histoire*, 1954.\n\n"
            "[^2]: J. Schumpeter, *op. cit.*, p. 4."
        )
        files, _, report = split(body)
        self.assertIn("[^1]: J. Schumpeter, *op. cit.*, p. 4.", files[1])
        item = report["distant_references"][0]
        self.assertEqual((item["file"], item["note"]), ("02-deux.md", "1"))
        self.assertEqual(
            item["probable_reference"], "J. Schumpeter, *Histoire*, 1954."
        )

    def test_missing_note(self):
        with self.assertRaises(ValueError):
            split("## Un\n\nTexte[^1].")


if __name__ == "__main__":
    unittest.main()
