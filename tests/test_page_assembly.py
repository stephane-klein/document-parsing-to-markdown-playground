"""Tests of the page assembly passes. No PDF and no model call."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from page_assembly import (  # noqa: E402
    apply_dollar_style,
    assemble_pages,
    remove_back_to_toc,
    split_blocks,
)
from page_text import markdown_to_text, words  # noqa: E402


def page(number, markdown, kind="body"):
    return {"page": number, "kind": kind, "markdown": markdown}


def line(text, left=45, right=100, top=100, height=10):
    return {
        "text": text,
        "left": left,
        "right": right,
        "top": top,
        "height": height,
    }


class PageAssemblyTest(unittest.TestCase):
    def test_citation_without_blank_line(self):
        markdown, _ = assemble_pages(
            [page(1, "> « A. »\n> « B. »")],
        )
        self.assertIn("> « A. »\n>\n> « B. »", markdown)

    def test_notes_without_blank_line(self):
        blocks = split_blocks("[^1]: A.\n[^2]: B.")
        notes = [block for block in blocks if block.kind == "note"]
        self.assertEqual(len(notes), 2)

    def test_paragraph_on_two_lines(self):
        lines = {
            1: [
                line(
                    "La première ligne remplit toute la largeur de la page.",
                    left=10,
                    right=100,
                    top=100,
                ),
                line(
                    "Seconde ligne suit sans retrait.",
                    left=10,
                    right=70,
                    top=80,
                ),
            ]
        }
        markdown, _ = assemble_pages(
            [
                page(
                    1,
                    "La première ligne remplit toute la largeur de la page.\n"
                    "Seconde ligne suit sans retrait.",
                )
            ],
            lines_by_page=lines,
        )
        self.assertIn(
            "La première ligne remplit toute la largeur de la page. "
            "Seconde ligne suit sans retrait.",
            markdown,
        )

    def test_cut_word(self):
        blocks = split_blocks("popula-\nrisé cette idée.")
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].text, "popularisé cette idée.")

    def test_hyphen_word(self):
        markdown, _ = assemble_pages(
            [page(1, "Tien-\nTsin est une ville.")],
            raw_pages=["Tien-Tsin"],
        )
        self.assertIn("Tien-Tsin", markdown)

    def test_cut_italic(self):
        blocks = split_blocks("*phrase en ita-*\n*lique* suite")
        self.assertEqual(blocks[0].text, "*phrase en italique* suite")

    def test_full_line(self):
        lines = {
            1: [
                line(
                    "La dernière ligne touche la marge.",
                    left=10,
                    right=100,
                    top=100,
                ),
                line(
                    "La ligne suivante ne prend pas de retrait.",
                    left=10,
                    right=70,
                    top=80,
                ),
            ]
        }
        markdown, _ = assemble_pages(
            [
                page(
                    1,
                    "La dernière ligne touche la marge.\n"
                    "La ligne suivante ne prend pas de retrait.",
                )
            ],
            lines_by_page=lines,
        )
        self.assertNotIn("\n\nLa ligne suivante", markdown)

    def test_indent(self):
        lines = {
            1: [
                line(
                    "La dernière ligne touche la marge.",
                    left=10,
                    right=100,
                    top=100,
                ),
                line(
                    "La ligne suivante prend un retrait.",
                    left=22,
                    right=70,
                    top=80,
                ),
            ]
        }
        markdown, _ = assemble_pages(
            [
                page(
                    1,
                    "La dernière ligne touche la marge.\n"
                    "La ligne suivante prend un retrait.",
                )
            ],
            lines_by_page=lines,
        )
        self.assertIn(
            "La dernière ligne touche la marge.\n\n"
            "La ligne suivante prend un retrait.",
            markdown,
        )

    def test_long_quotation(self):
        lines = {
            1: [line("Texte de la citation longue.", left=96, right=300)],
            2: [
                line("Suite de la citation longue.", left=96, right=300),
                line("Dernier paragraphe cité.", left=96, right=300),
            ],
        }
        markdown, _ = assemble_pages(
            [
                page(1, "> Texte de la citation longue."),
                page(
                    2,
                    "Suite de la citation longue.\n\nDernier paragraphe cité.",
                ),
            ],
            lines_by_page=lines,
            margins=(45, 45),
        )
        body = markdown.strip().split("\n\n[^", 1)[0]
        for row in body.splitlines():
            if row == ">":
                continue
            self.assertTrue(row.startswith("> ") or row.startswith(">"), row)

    def test_single_line_after_quotation(self):
        lines = {
            1: [line("Texte de la citation longue.", left=96, right=300)],
            2: [line("Ligne seule.", left=70, right=300)],
        }
        markdown, _ = assemble_pages(
            [
                page(1, "> Texte de la citation longue."),
                page(2, "Ligne seule."),
            ],
            lines_by_page=lines,
            margins=(45, 45),
        )
        self.assertNotIn("> Ligne seule", markdown)
        self.assertIn("Ligne seule.", markdown)

    def test_signature(self):
        lines = {
            1: [
                line("Texte de la citation.", left=50, right=300, top=120),
                line("JOSEPH A. SCHUMPETER,", left=100, right=250, top=100),
                line("*Histoire*", left=100, right=250, top=80),
            ]
        }
        markdown, _ = assemble_pages(
            [
                page(
                    1,
                    "> Texte de la citation.\n>\n"
                    "> JOSEPH A. SCHUMPETER,\n> *Histoire*",
                )
            ],
            lines_by_page=lines,
        )
        self.assertIn("> -- Joseph A. Schumpeter, *Histoire*", markdown)

    def test_neighbour_quotations(self):
        markdown, _ = assemble_pages(
            [page(1, "> Première citation.\n\n> Seconde citation.")],
        )
        self.assertIn("> Première citation.\n>\n> Seconde citation.", markdown)

    def test_callout(self):
        markdown, _ = assemble_pages(
            [page(1, "> [!NOTE]\n> Premier.\n>\n> Deuxième.")],
        )
        self.assertTrue(markdown.startswith("> [!NOTE]\n> Premier."))
        self.assertIn(">\n> Deuxième.", markdown)

    def test_cut_callout(self):
        lines = {
            1: [line("Premier paragraphe de l'encadré.", left=96, right=300)],
            2: [line("Suite du paragraphe.", left=96, right=300)],
        }
        markdown, _ = assemble_pages(
            [
                page(1, "> [!NOTE]\n> Premier paragraphe de l'encadré."),
                page(2, "> Suite du paragraphe."),
            ],
            lines_by_page=lines,
            margins=(45, 45),
        )
        self.assertIn(
            "> [!NOTE]\n> Premier paragraphe de l'encadré.\n>\n> Suite du paragraphe.",
            markdown,
        )

    def test_callout_and_quotation(self):
        markdown, _ = assemble_pages(
            [page(1, "> [!NOTE]\n> Encadré.\n\n> Citation ordinaire.")],
        )
        self.assertIn("> [!NOTE]\n> Encadré.\n\n> Citation ordinaire.", markdown)

    def test_table_without_header(self):
        rows = [
            "| A | B | C |",
            "| D | E | F |",
            "| G | H | I |",
            "| J | K | L |",
            "| M | N | O |",
            "| P | Q | R |",
        ]
        markdown, _ = assemble_pages([page(1, "\n".join(rows))])
        table_lines = [row for row in markdown.splitlines() if row.startswith("|")]
        self.assertTrue(table_lines[0].strip("| ").strip() == "")
        self.assertTrue(table_lines[1].startswith("|---|"))
        self.assertEqual(len(table_lines), 8)
        for row in rows:
            self.assertIn(row, markdown)

    def test_callout_words(self):
        text = markdown_to_text("> [!NOTE]\n> **Titre**")
        self.assertNotIn("note", words(text))
        self.assertIn("titre", words(text))

    def test_capital_heading(self):
        markdown, _ = assemble_pages(
            [page(1, "## LE CONTRÔLE DE L’ARGENT")],
        )
        self.assertIn("## Le contrôle de l’argent", markdown)

    def test_italic_heading(self):
        markdown, _ = assemble_pages(
            [page(1, "## *Le partage du surplus*")],
        )
        self.assertIn("## Le partage du surplus", markdown)

    def test_separator(self):
        for symbol in ("*", "* * *", "\\*"):
            with self.subTest(symbol=symbol):
                markdown, _ = assemble_pages(
                    [page(1, f"Avant.\n\n{symbol}\n\nAprès.")]
                )
                self.assertIn("Avant.\n\n---\n\nAprès.", markdown)

    def test_ordinals(self):
        markdown, _ = assemble_pages(
            [
                page(
                    1,
                    "XVIIIᵉ siècle, 1<sup>er</sup> et mot<sup>14</sup>.",
                )
            ],
        )
        self.assertIn("XVIIIe siècle", markdown)
        self.assertIn("1er", markdown)
        self.assertIn("<sup>14</sup>", markdown)

    def test_endnotes(self):
        markdown, _ = assemble_pages(
            [
                page(1, "Chapitre un[^1] et deux[^2]."),
                page(2, "Chapitre deux[^1] et deux[^2]."),
                page(90, "[^1]: Premier.\n[^2]: Deuxieme.", kind="notes"),
                page(91, "[^1]: Troisieme.\n[^2]: Quatrieme.", kind="notes"),
            ],
        )
        self.assertIn("[^1]: Premier.", markdown)
        self.assertIn("[^2]: Deuxieme.", markdown)
        self.assertIn("[^3]: Troisieme.", markdown)
        self.assertIn("[^4]: Quatrieme.", markdown)
        self.assertIn("Chapitre un[^1] et deux[^2].", markdown)

    def test_note_continuation(self):
        markdown, _ = assemble_pages(
            [
                page(1, "Texte[^1].\n\n[^1]: Début de la note"),
                page(2, "[^previous]: fin de la note."),
            ],
        )
        self.assertIn("[^1]: Début de la note fin de la note.", markdown)

    def test_letters_and_numbers(self):
        markdown, _ = assemble_pages(
            [
                page(
                    1,
                    "Appel[^a] et [^13].\n\n[^a]: Note a.\n[^13]: Note treize.",
                )
            ],
        )
        self.assertIn("Appel[^1] et [^2].", markdown)
        self.assertIn("[^1]: Note a.", markdown)
        self.assertIn("[^2]: Note treize.", markdown)

    def test_superscript_letter(self):
        markdown, _ = assemble_pages(
            [
                page(
                    1,
                    "La linguistiqueᵃ et le XIXᵉ siècle.\n\n[^a]: A.",
                )
            ],
        )
        self.assertIn("linguistique[^1]", markdown)
        self.assertIn("XIXe siècle", markdown)
        self.assertIn("[^1]: A.", markdown)

    def test_long_note_continuation(self):
        markdown, _ = assemble_pages(
            [
                page(1, "Texte[^1].\n\n[^1]: Début"),
                page(2, "[^previous]: A.\n\n    Second paragraphe."),
            ],
        )
        self.assertIn("[^1]: Début A.", markdown)
        self.assertIn("    Second paragraphe.", markdown)

    def test_navigation_link(self):
        markdown, _ = assemble_pages(
            [
                page(
                    1,
                    "Texte.\n\nRetour à la table des matières\n\nAutre texte.",
                )
            ],
        )
        self.assertNotIn("Retour à la table des matières", markdown)
        self.assertIn("Texte.", markdown)
        self.assertIn("Autre texte.", markdown)
        self.assertEqual(
            remove_back_to_toc("[Retour à la table des matières](#toc)").strip(),
            "",
        )

    def test_heading_and_number(self):
        markdown, _ = assemble_pages(
            [page(1, "# II\n\n# LA LIBERTÉ ET LES PRIX")],
        )
        self.assertIn("# II", markdown)
        self.assertIn("# La liberté et les prix", markdown)

    def test_cut_table(self):
        markdown, _ = assemble_pages(
            [
                page(
                    1,
                    "| A | B | C |\n|---|---|---|\n| 1 | 2 | 3 |\n| 4 | 5 | 6 |",
                ),
                page(2, "| 7 | 8 | 9 |\n| 10 | 11 | 12 |"),
            ],
        )
        table_lines = [row for row in markdown.splitlines() if row.startswith("|")]
        self.assertEqual(len(table_lines), 6)
        self.assertNotIn("|  |  |  |", markdown)
        for text in ("| 1 | 2 | 3 |", "| 4 | 5 | 6 |", "| 7 | 8 | 9 |", "| 10 | 11 | 12 |"):
            self.assertIn(text, markdown)

    def test_dollars(self):
        markdown = apply_dollar_style("5 $ et 10 $\n\n$x = 2$")
        self.assertIn("5 \\$ et 10 \\$", markdown)
        self.assertIn("$x = 2$", markdown)

    def test_blank_page(self):
        markdown, _ = assemble_pages(
            [
                page(1, "Début du paragraphe"),
                page(2, "", kind="blank"),
                page(3, "fin du paragraphe."),
            ],
        )
        self.assertIn("Début du paragraphe fin du paragraphe.", markdown)
        self.assertNotIn("\n\nfin du paragraphe.", markdown)


if __name__ == "__main__":
    unittest.main()
