"""Структуры данных агента."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Requirement:
    rid: str                 # идентификатор в отчёте: R-01
    doc_id: str              # идентификатор в документе: Ф-1, НФТ, API-param amount … или «—»
    section: str             # раздел документа
    line_start: int
    line_end: int
    quote: str               # точная цитата из документа
    summary: str             # краткая формулировка
    kind: str = "functional"  # functional / nonfunctional / data / integration / acceptance / api / ui / process / other


@dataclass
class Finding:
    fid: str
    scope: str               # "req" (отдельное требование) или "set" (набор)
    rids: list[str]          # к каким требованиям относится
    criterion: str           # ключ критерия из criteria.py
    severity: str            # critical / major / minor
    quote: str               # цитата-доказательство из документа
    problem: str             # в чём дефект
    recommendation: str      # как исправить
    question: str = ""       # уточняющий вопрос к аналитику
    source: str = "llm"      # llm / rule
    line: int = 0            # строка документа (заполняет верификатор)
    section: str = ""
    verified: bool = False   # цитата найдена в документе
    extra_quotes: list[str] = field(default_factory=list)


@dataclass
class Verdict:
    criterion: str
    status: str              # pass / partial / fail / na
    comment: str = ""


@dataclass
class ReqAssessment:
    rid: str
    verdicts: list[Verdict]
    note: str = ""


@dataclass
class Question:
    qid: str
    priority: str            # high / medium / low
    question: str
    why: str
    rids: list[str]
    options: list[str] = field(default_factory=list)


@dataclass
class TestCase:
    tid: str
    rids: list[str]
    title: str
    given: str
    when: str
    then: str
    status: str              # ok (ожидаемый результат однозначен) / blocked (нельзя определить по документу)
    blocker: str = ""


@dataclass
class Report:
    doc_title: str
    doc_path: str
    doc_sha256: str
    doc_format: str
    doc_lines: int
    run_at: str
    model: str
    agent_version: str
    duration_s: float
    llm_calls: int
    llm_cached: int
    tokens_in: int
    tokens_out: int
    requirements: list[Requirement]
    assessments: list[ReqAssessment]
    findings: list[Finding]
    set_verdicts: list[Verdict]
    questions: list[Question]
    tests: list[TestCase]
    coverage: list[dict]
    verdict: str
    verdict_reason: str
    fix_first: list[str]
    unverified: list[Finding] = field(default_factory=list)
    mode: str = "full"
    pipeline_log: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)
