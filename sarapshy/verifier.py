"""Верификатор доказательств (anti-hallucination).

Каждая цитата замечания ищется в исходном документе: точно, затем после
нормализации (регистр, пробелы, кавычки, markdown), затем нечётко (difflib).
Найденная цитата заменяется на фактический текст документа и получает номер строки.
Замечания без подтверждения не попадают в основной отчёт — они выводятся в
отдельном приложении как «неподтверждённые».
"""
from __future__ import annotations

import difflib
import re

from .loader import Document
from .models import Finding, Requirement


def _norm(s: str) -> str:
    s = s.lower().replace("ё", "е")
    s = re.sub(r"[*`_«»\"'“”„]", "", s)
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip()


class Locator:
    def __init__(self, doc: Document):
        self.doc = doc
        self.norm_lines = [_norm(ln) for ln in doc.lines]

    def find(self, quote: str, hint_line: int = 0) -> tuple[int, str, float]:
        """Вернуть (номер строки, фактический текст, уверенность) или (0, quote, 0)."""
        q = _norm(quote).rstrip(".… ")
        if len(q) < 3:
            return 0, quote, 0.0
        # 1) в одной строке
        hits = [i for i, ln in enumerate(self.norm_lines, 1) if q in ln]
        if hits:
            best = min(hits, key=lambda i: abs(i - hint_line)) if hint_line else hits[0]
            return best, self._exact_span(best, quote), 1.0
        # 2) через границу строк (абзац)
        for i in range(len(self.norm_lines)):
            joined = " ".join(self.norm_lines[i:i + 3])
            if q in joined:
                return i + 1, quote, 0.95
        # 3) нечётко: лучшее окно в строке
        best = (0, 0.0)
        for i, ln in enumerate(self.norm_lines, 1):
            if not ln:
                continue
            sm = difflib.SequenceMatcher(None, q, ln, autojunk=False)
            m = sm.find_longest_match(0, len(q), 0, len(ln))
            ratio = m.size / max(len(q), 1)
            if ratio > best[1]:
                best = (i, ratio)
        if best[1] >= 0.72:
            return best[0], self.doc.lines[best[0] - 1].strip(), round(best[1], 2)
        return 0, quote, round(best[1], 2)

    def _exact_span(self, line_no: int, quote: str) -> str:
        line = self.doc.lines[line_no - 1]
        q = quote.strip().strip("«»\"").rstrip(".…")
        idx = line.lower().replace("ё", "е").find(q.lower().replace("ё", "е"))
        return line[idx:idx + len(q)] if idx >= 0 else quote.strip()


def verify_requirements(doc: Document, reqs: list[Requirement]) -> list[Requirement]:
    loc = Locator(doc)
    out = []
    for r in reqs:
        line, text, conf = loc.find(r.quote, r.line_start)
        if conf == 0:
            # цитата не найдена — берём текст по указанным строкам, если они валидны
            if 0 < r.line_start <= len(doc.lines) and doc.lines[r.line_start - 1].strip():
                r.quote = doc.lines[r.line_start - 1].strip()
            else:
                continue
        else:
            r.quote = text
            if not (r.line_start <= line <= max(r.line_end, r.line_start)):
                r.line_start = r.line_end = line
        r.section = doc.section_of(r.line_start)
        out.append(r)
    return out


def verify_findings(doc: Document, findings: list[Finding], reqs: list[Requirement]) -> tuple[list[Finding], list[Finding]]:
    loc = Locator(doc)
    by_rid = {r.rid: r for r in reqs}
    ok, bad = [], []
    for f in findings:
        hint = by_rid[f.rids[0]].line_start if f.rids and f.rids[0] in by_rid else f.line
        line, text, conf = loc.find(f.quote, hint)
        if conf > 0:
            f.line, f.quote, f.verified = line, text, True
            f.section = doc.section_of(line)
            f.extra_quotes = [loc.find(q)[1] for q in f.extra_quotes if loc.find(q)[2] > 0]
            if not f.rids:  # привязать к требованию по строке
                f.rids = [r.rid for r in reqs if r.line_start <= line <= r.line_end][:1]
            ok.append(f)
        else:
            f.verified = False
            bad.append(f)
    return ok, bad
