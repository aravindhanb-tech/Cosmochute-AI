"""Builds a small synthetic engineering PDF (no external tools): page 1 has two text columns, page 2 has a ruled table and a
formula line. All content is invented test data."""
from __future__ import annotations

LEFT = ["Thermal Design Overview", "The rover chassis keeps the battery pack", "between minus twenty and plus forty degrees",
        "Celsius during lunar night survival.", "Heaters are sized from the worst case", "radiator view factor at the south pole."]
RIGHT = ["Power Budget Notes", "Peak drive power is limited to one hundred", "sixty watts per wheel pair in normal mode.",
         "The soft start circuit caps inrush current", "below two amperes for at most ten ms.", "See Table 1 on the next page."]
TABLE = [["Subsystem", "Mass (kg)", "Power (W)"], ["Chassis", "12.4", "5"], ["Battery", "8.1", "0"],
         ["Drive", "6.3", "160"], ["Avionics", "2.2", "18"]]


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _text(x: float, y: float, s: str, size: int = 11) -> str:
    return f"BT /F1 {size} Tf {x:.1f} {y:.1f} Td ({_esc(s)}) Tj ET\n"


def build() -> bytes:
    p1 = "".join(_text(56, 760 - i * 18, s, 15 if i == 0 else 11) for i, s in enumerate(LEFT))
    p1 += "".join(_text(320, 760 - i * 18, s, 15 if i == 0 else 11) for i, s in enumerate(RIGHT))
    p2 = _text(56, 770, "Table 1: Mass and power by subsystem", 13)
    x0, y0, cw, rh = 56, 740, 160, 24
    rows, cols = len(TABLE), len(TABLE[0])
    lines = "0.8 w\n"
    for r in range(rows + 1):
        lines += f"{x0} {y0 - r * rh} m {x0 + cols * cw} {y0 - r * rh} l S\n"
    for c in range(cols + 1):
        lines += f"{x0 + c * cw} {y0} m {x0 + c * cw} {y0 - rows * rh} l S\n"
    p2 += lines
    for r, row in enumerate(TABLE):
        for c, cell in enumerate(row):
            p2 += _text(x0 + c * cw + 8, y0 - r * rh - 16, cell)
    p2 += _text(56, 560, "Thermal balance:", 12)
    p2 += _text(180, 560, "Q = e s A (T^4 - Ts^4)", 12)
    p2 += _text(56, 520, "where e is emissivity, s the Stefan-Boltzmann constant and A the radiator area.", 11)

    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 7 0 R >> >> /Contents 4 0 R >>",
            None,
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 7 0 R >> >> /Contents 6 0 R >>",
            None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    streams = {3: p1, 5: p2}
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs):
        offsets.append(len(out))
        if o is None:
            data = streams[i].encode("latin-1")
            out += f"{i + 1} 0 obj\n<< /Length {len(data)} >>\nstream\n".encode() + data + b"endstream\nendobj\n"
        else:
            out += f"{i + 1} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{off:010d} 00000 n \n" for off in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


if __name__ == "__main__":
    import sys

    open(sys.argv[1] if len(sys.argv) > 1 else "fixture.pdf", "wb").write(build())
