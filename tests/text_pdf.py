"""A real one-page PDF of a few lines of text, as a CV or a letter made outside applAI is."""

import re


def text_pdf(*lines: str) -> bytes:
    """The PDF of lines, one under the other at the top of page 1, in Helvetica (WinAnsi)."""
    shown = " ".join("(" + re.sub(r"([\\()])", r"\\\1", line) + ") '" for line in lines)
    stream = f"BT /F1 12 Tf 72 800 Td 14 TL {shown} ET".encode("cp1252")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R"
        b" >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
    ]  # fmt: skip
    pdf, offsets = b"%PDF-1.4\n", list[int]()
    for number, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return pdf + b"xref\n0 6\n0000000000 65535 f \n%strailer\n<< /Size 6 /Root 1 0 R >>\n" \
        b"startxref\n%d\n%%%%EOF\n" % (xref, len(pdf))  # fmt: skip
