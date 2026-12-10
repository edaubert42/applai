"""The fonts a PDF embeds, to check that a CV or a letter is set in the font ApplAI ships."""

import re


def embedded_fonts(pdf: bytes) -> set[str]:
    """The names of the fonts embedded in the PDF, without their subset prefix."""
    names = re.findall(rb"/FontName\s*/(?:[A-Z]{6}\+)?([^\s/>]+)", pdf)
    return {name.decode("ascii") for name in names}
