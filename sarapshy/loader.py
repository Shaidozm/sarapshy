"""Чтение документа требований: Markdown/TXT, PDF, DOCX.

Документ нормализуется в список строк с номерами — это «система координат»,
на которую ссылается каждое замечание отчёта (строка + раздел).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Document:
    path: Path
    title: str
    lines: list[str]
    sha256: str
    fmt: str
    sections: list[tuple[int, int, str]] = field(default_factory=list)  # (line_no, level, title)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def numbered(self) -> str:
        """Текст с номерами строк для LLM (L001: ...)."""
        return "\n".join(f"L{i:03d}: {ln}" for i, ln in enumerate(self.lines, 1) if ln.strip())

    def section_of(self, line_no: int) -> str:
        """Путь раздела для строки: «Часть A › Функциональные требования»."""
        path: dict[int, str] = {}
        for ln, level, title in self.sections:
            if ln > line_no:
                break
            path[level] = title
            for deeper in [k for k in path if k > level]:
                del path[deeper]
        return " › ".join(path[k] for k in sorted(path) if k > 1) or "—"


def _read_pdf(path: Path) -> str:
    import pymupdf

    with pymupdf.open(path) as pdf:
        return "\n".join(page.get_text("text") for page in pdf)


def _read_docx(path: Path) -> str:
    import docx

    d = docx.Document(str(path))
    out: list[str] = []
    for block in d.element.body.iterchildren():
        tag = block.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = docx.text.paragraph.Paragraph(block, d)
            style = (p.style.name or "").lower() if p.style is not None else ""
            m = re.search(r"heading (\d)", style)
            prefix = "#" * int(m.group(1)) + " " if m else ""
            out.append(prefix + p.text)
        elif tag == "tbl":
            t = docx.table.Table(block, d)
            for r_i, row in enumerate(t.rows):
                out.append("| " + " | ".join(c.text.strip() for c in row.cells) + " |")
                if r_i == 0:
                    out.append("|" + "---|" * len(row.cells))
    return "\n".join(out)


def load(path: str | Path) -> Document:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Файл не найден: {p}")
    ext = p.suffix.lower()
    if ext == ".pdf":
        raw, fmt = _read_pdf(p), "PDF"
    elif ext == ".docx":
        raw, fmt = _read_docx(p), "DOCX"
    else:
        raw, fmt = p.read_text(encoding="utf-8-sig"), "Markdown" if ext in (".md", ".markdown") else "Text"

    raw = raw.replace("\r\n", "\n").replace(" ", " ")
    lines = [ln.rstrip() for ln in raw.split("\n")]
    sections = []
    for i, ln in enumerate(lines, 1):
        m = re.match(r"^(#{1,6})\s+(.*)$", ln)
        if m:
            sections.append((i, len(m.group(1)), m.group(2).strip()))
    title = next((t for _, lvl, t in sections if lvl == 1), None) or \
        next((ln.strip() for ln in lines if len(ln.strip()) > 3), p.stem)
    return Document(path=p, title=title, lines=lines,
                    sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(), fmt=fmt, sections=sections)
