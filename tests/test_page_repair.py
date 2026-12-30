"""Tests of the rules that read several pages. No PDF and no model call."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from page_assembly import assemble_pages  # noqa: E402
from page_notes import match_notes  # noqa: E402

BODY = (
    ("La première ligne du texte touche la marge de gauche et celle de droite,", 50),
    ("la deuxième ligne du texte touche la marge de gauche et celle de droite,", 50),
    ("la troisième ligne du texte touche la marge de gauche et celle de droite.", 50),
)
BODY_TEXT = " ".join(text for text, _ in BODY)
QUOTE = (
    ("Une citation commence plus loin que la marge du texte,", 90),
    ("et sa deuxième ligne commence exactement au même endroit.", 90),
)
QUOTE_TEXT = " ".join(text for text, _ in QUOTE)


def page(number, markdown, kind="body"):
    return {"page": number, "kind": kind, "markdown": markdown}


def lines(*items):
    """Return printed lines, from the top of a page to its bottom.

    An item holds a text and its left edge, then sometimes its size.
    """
    return [
        {
            "text": item[0],
            "left": item[1],
            "right": 400,
            "top": 700 - 20 * index,
            "height": item[2] if len(item) > 2 else 10,
        }
        for index, item in enumerate(items)
    ]


class NoteRepairTest(unittest.TestCase):
    def repairs(self, report):
        return [(item["page"], item["repair"]) for item in report["repaired_notes"]]

    def test_paragraph_below_a_note(self):
        markdown, report = assemble_pages(
            [
                page(1, "Un appel[^1] et un autre[^2]."),
                page(2, "[^1]: Voir :\n\nUn livre.\n\n[^2]: Fin.", "notes"),
            ]
        )
        self.assertIn("[^1]: Voir :\n\n    Un livre.\n\n[^2]: Fin.", markdown)
        self.assertEqual(self.repairs(report), [(2, "paragraphs of a note")])

    def test_paragraph_below_a_notes_heading(self):
        markdown, report = assemble_pages(
            [
                page(1, "Un appel[^1]."),
                page(2, "[^1]: Une note.\n\n# Sources\n\nUn texte.", "notes"),
            ]
        )
        self.assertIn("Un texte.\n\n[^1]: Une note.", markdown)
        self.assertEqual(self.repairs(report), [])

    def test_note_continues_on_a_notes_page(self):
        first = "Un appel[^1] et un autre[^2].\n\n[^1]: La note commence ici et"
        markdown, _ = assemble_pages(
            [page(1, first), page(2, "elle finit là.\n\n[^2]: Fin.", "notes")],
            lines_by_page={
                1: lines(
                    ("Un appel1 et un autre2.", 50, 10),
                    ("1. La note commence ici et", 50, 7),
                ),
                2: lines(("elle finit là.", 50, 7), ("2. Fin.", 50, 7)),
            },
        )
        self.assertIn("[^1]: La note commence ici et elle finit là.", markdown)

    def test_body_text_on_a_notes_page(self):
        first = "Un appel[^1], un autre[^2] et\n\n[^1]: Une note entière."
        markdown, _ = assemble_pages(
            [page(1, first), page(2, "la phrase finit là.\n\n[^2]: Fin.", "notes")],
            lines_by_page={
                1: lines(
                    ("Un appel1, un autre2 et", 50, 10), ("1. Une note entière.", 50, 7)
                ),
                2: lines(("la phrase finit là.", 50, 10), ("2. Fin.", 50, 7)),
            },
        )
        self.assertIn("un autre[^2] et la phrase finit là.", markdown)

    def test_list_before_notes(self):
        markdown, report = assemble_pages(
            [
                page(1, "Un[^1], deux[^2] et trois[^3]."),
                page(2, "La fin du chapitre.\n\n1. Note A.\n2. Note B."),
                page(3, "3. Note C.", "notes"),
            ]
        )
        self.assertIn("[^1]: Note A.\n\n[^2]: Note B.\n\n[^3]: Note C.", markdown)
        self.assertEqual(self.repairs(report), [(2, "list before notes")])

    def test_real_list_before_notes(self):
        markdown, _ = assemble_pages(
            [
                page(1, "Un appel[^1].\n\n1. Un point.\n2. Un autre point."),
                page(2, "1. Une note.", "notes"),
            ]
        )
        self.assertIn("1. Un point.\n2. Un autre point.", markdown)

    def test_page_between_notes(self):
        markdown, _ = assemble_pages(
            [
                page(1, "Un appel[^1] et un autre[^2]."),
                page(2, "[^1]: La note commence", "notes"),
                page(3, "et elle remplit une page."),
                page(4, "[^2]: Fin.", "notes"),
            ]
        )
        self.assertIn("[^1]: La note commence et elle remplit une page.", markdown)

    def test_printed_label(self):
        markdown, _ = assemble_pages(
            [
                page(1, "Un appel[^1] et un autre[^2]."),
                page(2, "[^previous]: 1. Une note.\n\n[^2]: Fin.", "notes"),
            ]
        )
        self.assertIn("[^1]: Une note.\n\n[^2]: Fin.", markdown)

    def test_repeated_label(self):
        markdown, _ = assemble_pages(
            [
                page(1, "Un appel[^8] et un autre[^9]."),
                page(2, "[^8]: La note commence", "notes"),
                page(3, "[^8]: et elle finit là.\n\n[^9]: Fin.", "notes"),
            ]
        )
        self.assertIn("[^1]: La note commence et elle finit là.", markdown)

    def test_same_number_with_its_own_call(self):
        markdown, _ = assemble_pages(
            [
                page(1, "Un appel[^1].\n\n[^1]: Note A.", "notes"),
                page(2, "Un autre appel[^1].\n\n[^1]: Note B.", "notes"),
            ]
        )
        self.assertIn("[^1]: Note A.\n\n[^2]: Note B.", markdown)

    def test_invented_note(self):
        pages = [page(1, f"{BODY_TEXT} Un appel[^1].\n\n[^1]: Voir plus loin.")]
        raw_pages = [f"{BODY_TEXT} Un appel1."]
        markdown, report = assemble_pages(pages, raw_pages=raw_pages)
        self.assertNotIn("Voir plus loin", markdown)
        self.assertEqual(self.repairs(report), [(1, "invented note")])
        markdown, _ = assemble_pages(pages, raw_pages=raw_pages, scanned=True)
        self.assertIn("[^1]: Voir plus loin.", markdown)

    def test_page_without_text_layer(self):
        pages = [page(1, f"{BODY_TEXT} Un appel[^1].\n\n[^1]: Voir plus loin.")]
        markdown, _ = assemble_pages(pages, raw_pages=["12"])
        self.assertIn("[^1]: Voir plus loin.", markdown)


class NoteMatchTest(unittest.TestCase):
    def test_wrong_digit(self):
        calls = [(10, "40"), (11, "41"), (12, "42")]
        texts = [(90, "40"), (90, "47"), (90, "42")]
        self.assertEqual(match_notes(calls, texts, {90}), {0: 0, 1: 1, 2: 2})

    def test_lost_digit(self):
        calls = [(10, "30"), (11, "3"), (12, "32")]
        texts = [(90, "30"), (90, "31"), (90, "32")]
        self.assertEqual(match_notes(calls, texts, {90}), {0: 0, 1: 1, 2: 2})

    def test_missing_call(self):
        calls = [(10, "5"), (12, "7")]
        texts = [(90, "5"), (90, "6"), (90, "7")]
        self.assertEqual(match_notes(calls, texts, {90}), {0: 0, 1: 2})

    def test_rare_name(self):
        calls, texts = [(10, "12")], [(90, "29")]
        self.assertEqual(match_notes(calls, texts, {90}), {})
        names = {
            "page_texts": {10: "Une étude de Milgram.", 11: "Une autre page."},
            "note_texts": ["MILGRAM, Stanley, 1967."],
        }
        self.assertEqual(match_notes(calls, texts, {90}, **names), {0: 0})


class RunningTitleTest(unittest.TestCase):
    def test_book_title(self):
        markdown, report = assemble_pages(
            [
                page(3, "Une phrase commence ici et"),
                page(4, "# LE LIVRE\n\nelle finit là."),
                page(5, "Un texte."),
                page(6, "Un autre texte."),
            ],
            lines_by_page={
                4: lines(("4 LE LIVRE", 50), ("elle finit là.", 50)),
                6: lines(("6 LE LIVRE", 50), ("Un autre texte.", 50)),
            },
            title="Le livre",
        )
        self.assertIn("Une phrase commence ici et elle finit là.", markdown)
        self.assertEqual(
            report["removed_running_titles"], [{"page": 4, "text": "LE LIVRE"}]
        )

    def test_first_heading_stays(self):
        markdown, _ = assemble_pages(
            [
                page(3, "# La crise\n\nUn texte."),
                page(5, "# La crise\n\nUn autre texte."),
                page(7, "Un dernier texte."),
            ],
            lines_by_page={
                3: lines(("La crise", 50), ("Un texte.", 50)),
                5: lines(("La crise 5", 50), ("Un autre texte.", 50)),
                7: lines(("La crise 7", 50), ("Un dernier texte.", 50)),
            },
        )
        self.assertEqual(markdown.count("La crise"), 1)
        self.assertIn("# La crise\n\nUn texte.", markdown)

    def test_numbered_headings_stay(self):
        markdown, _ = assemble_pages(
            [
                page(3, "# Partie I\n\nUn texte."),
                page(5, "# Partie II\n\nUn autre texte."),
            ],
            lines_by_page={
                3: lines(("Partie I", 50), ("Un texte.", 50)),
                5: lines(("Partie II", 50), ("Un autre texte.", 50)),
            },
        )
        self.assertIn("# Partie II", markdown)


class QuotationTest(unittest.TestCase):
    def assemble(self, markdown, *items):
        """Assemble one page: a body text, then the given blocks and lines."""
        return assemble_pages(
            [page(1, f"{BODY_TEXT}\n\n{markdown}")],
            lines_by_page={1: lines(*BODY, *items)},
        )[0]

    def test_set_in_paragraph(self):
        self.assertIn(f"> {QUOTE_TEXT}", self.assemble(QUOTE_TEXT, *QUOTE))

    def test_first_line_indent(self):
        first, second = QUOTE
        markdown = self.assemble(QUOTE_TEXT, (first[0], 62), (second[0], 50))
        self.assertNotIn(">", markdown)

    def test_centred_text(self):
        text = "Un texte centré sur la page, avec trois lignes, est un titre."
        parts = ("Un texte centré sur la page,", "avec trois lignes,", "est un titre.")
        items = zip(parts, (120, 160, 190))
        self.assertNotIn(">", self.assemble(text, *items))

    def test_single_line(self):
        self.assertNotIn(">", self.assemble("Une ligne seule.", ("Une ligne seule.", 90)))

    def test_single_line_after_a_quotation(self):
        text = "Une dernière ligne."
        markdown = self.assemble(f"{QUOTE_TEXT}\n\n{text}", *QUOTE, (text, 112))
        self.assertIn(f"> {QUOTE_TEXT}\n>\n> {text}", markdown)

    def test_signature_after_a_quotation(self):
        text = "Karl Marx"
        markdown = self.assemble(f"{QUOTE_TEXT}\n\n{text}", *QUOTE, (text, 300))
        self.assertIn(f"> {QUOTE_TEXT}\n>\n> -- Karl Marx", markdown)

    def test_end_of_a_list_item(self):
        first, second = "Le premier point", "continue sur la page d’après, sans retrait."
        markdown, _ = assemble_pages(
            [page(1, f"{BODY_TEXT}\n\n1. {first}"), page(2, f"{second}\n\n{BODY_TEXT}")],
            lines_by_page={
                1: lines(*BODY, (f"1. {first}", 90)),
                2: lines(("continue sur la page", 90), ("d’après, sans retrait.", 90), *BODY),
            },
        )
        self.assertIn(f"1. {first} {second}", markdown)

    def test_title_and_source_before_a_quotation(self):
        title, source = "Un titre de journal", "Le Journal, 26 février 2016"
        markdown = self.assemble(
            f"{title}\n\n{source}\n\n{QUOTE_TEXT}", (title, 110), (source, 280), *QUOTE
        )
        self.assertIn(f"> {title}\n>\n> {source}\n>\n> {QUOTE_TEXT}", markdown)


if __name__ == "__main__":
    unittest.main()
