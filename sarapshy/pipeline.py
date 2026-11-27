"""Оркестратор агента: конвейер из 7 шагов.

1. Загрузка и нормализация документа (строки = координаты для ссылок).
2. Нарезка на требования (LLM) + проверка цитат по документу.
3. Детерминированные проверки (linter) — без LLM.
4. Проверка каждого требования по 9 критериям ISO 29148 (LLM, пакетами).
5. Проверка набора требований + матрица трассируемости (LLM).
6. Агент-критик: удаление ложных срабатываний и дублей, калибровка серьёзности (LLM)
   и верификатор цитат (код): неподтверждённое уходит в приложение.
7. Тест-зонд и уточняющие вопросы (LLM) → итоговый вердикт → отчёт.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

from . import __version__, linter, prompts
from .criteria import INDIVIDUAL, SET, SEVERITY_ORDER
from .loader import Document, load
from .llm import LLM
from .models import Finding, Question, ReqAssessment, Report, Requirement, TestCase, Verdict
from .verifier import verify_findings, verify_requirements

ALMATY = timezone(timedelta(hours=5))


def agent_version() -> str:
    try:
        root = Path(__file__).resolve().parent.parent
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True,
                             text=True, timeout=5).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "sarapshy"], cwd=root, capture_output=True,
                               text=True, timeout=5).stdout.strip()
        tag = subprocess.run(["git", "describe", "--tags", "--exact-match"], cwd=root, capture_output=True,
                             text=True, timeout=5).stdout.strip()
        if sha:
            return f"v{__version__} ({tag + ', ' if tag else ''}commit {sha}{', есть незакоммиченные изменения' if dirty else ''})"
    except Exception:  # noqa: BLE001
        pass
    return f"v{__version__} (вне git)"


def _say(msg: str):
    print(msg, flush=True)


def _reqs_block(reqs: list[Requirement]) -> str:
    return "\n".join(f"{r.rid} [{r.doc_id}] (L{r.line_start:03d}–L{r.line_end:03d}, {r.kind}): {r.quote}" for r in reqs)


def _findings_block(fs: list[Finding]) -> str:
    return "\n".join(f"{f.fid} | {','.join(f.rids) or 'набор'} | {f.criterion} | {f.severity} | «{f.quote}» | {f.problem}"
                     for f in fs)


# --------------------------------------------------------------------------- шаг 2
def extract(doc: Document, llm: LLM) -> list[Requirement]:
    data = llm.json(prompts.SYSTEM, prompts.EXTRACT.format(doc=doc.numbered()), "Нарезка требований")
    reqs = []
    for i, r in enumerate(data.get("requirements", []), 1):
        reqs.append(Requirement(rid=f"R-{i:02d}", doc_id=str(r.get("doc_id") or "—"), section="",
                                line_start=int(r.get("line_start") or 0), line_end=int(r.get("line_end") or 0),
                                quote=str(r.get("quote") or ""), summary=str(r.get("summary") or ""),
                                kind=str(r.get("kind") or "other")))
    reqs = verify_requirements(doc, reqs)
    for i, r in enumerate(reqs, 1):  # перенумерация после фильтра
        r.rid = f"R-{i:02d}"
    return reqs


def extract_offline(doc: Document) -> list[Requirement]:
    """Резервная нарезка без LLM: пункты списков, абзацы разделов требований, строки критериев приёмки."""
    reqs: list[Requirement] = []
    skip = re.compile(r"Общие сведения|Ревью требований|Блок согласующих|Общие параметры|Статусы|Схема", re.I)
    for i, ln in enumerate(doc.lines, 1):
        s = ln.strip()
        sec = doc.section_of(i)
        if not s or s.startswith("#") or skip.search(sec) or s.startswith("```") or s.startswith("|:") or s.startswith("| :"):
            continue
        m = re.match(r"^\*\s+\*\*(.+?)\*\*\s*(.*)$", s)
        if m:
            reqs.append(Requirement("", m.group(1).rstrip(".:"), sec, i, i, m.group(2), m.group(2)[:90],
                                    "functional" if re.match(r"Ф-", m.group(1)) else "api"))
            continue
        if s.startswith("|") and "Критерии приемки" in sec and not re.search(r"Исходные условия", s):
            cells = [c.strip() for c in s.strip("|").split("|")]
            reqs.append(Requirement("", "Критерий приёмки", sec, i, i, s, " → ".join(cells)[:90], "acceptance"))
            continue
        if re.match(r"^\d+\.\s", s) and re.search(r"Логика|Особые правила", sec):
            reqs.append(Requirement("", sec.split(" › ")[-1] + " " + s.split(".")[0], sec, i, i, s, s[:90], "api"))
            continue
        if not s.startswith(("|", "*", "-", ">")) and re.search(r"требования|Цели|Дизайн|Sequence|BPMN|Архитектура", sec, re.I):
            reqs.append(Requirement("", sec.split(" › ")[-1], sec, i, i, s, s[:90], "other"))
    for k, r in enumerate(reqs, 1):
        r.rid = f"R-{k:02d}"
    return reqs


# --------------------------------------------------------------------------- шаг 4
def assess(doc: Document, reqs: list[Requirement], llm: LLM, batch: int = 7):
    from concurrent.futures import ThreadPoolExecutor

    parts = [reqs[b:b + batch] for b in range(0, len(reqs), batch)]

    def one(part):
        return part, llm.json(prompts.SYSTEM, prompts.ASSESS.format(
            criteria=prompts.criteria(), checklist=prompts.CHECKLIST, reqs=_reqs_block(part), doc=doc.numbered()),
            f"Проверка требований {part[0].rid}–{part[-1].rid}")

    assessments: list[ReqAssessment] = []
    findings: list[Finding] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        results = list(ex.map(one, parts))
    for part, data in results:
        for a in data.get("assessments", []):
            rid = a.get("rid")
            if rid not in {r.rid for r in part}:
                continue
            verdicts = []
            for key in INDIVIDUAL:
                v = (a.get("verdicts") or {}).get(key) or {}
                verdicts.append(Verdict(key, str(v.get("status", "na")), str(v.get("comment", ""))))
            assessments.append(ReqAssessment(rid, verdicts))
            for f in a.get("findings", []) or []:
                findings.append(Finding(fid="", scope="req", rids=[rid], criterion=str(f.get("criterion", "")),
                                        severity=str(f.get("severity", "minor")), quote=str(f.get("quote", "")),
                                        problem=str(f.get("problem", "")),
                                        recommendation=str(f.get("recommendation", "")),
                                        question=str(f.get("question", ""))))
    assessments.sort(key=lambda a: a.rid)
    return assessments, findings


# --------------------------------------------------------------------------- шаг 5
def assess_set(doc: Document, reqs: list[Requirement], llm: LLM):
    data = llm.json(prompts.SYSTEM, prompts.SET.format(criteria=prompts.criteria(), checklist=prompts.CHECKLIST, reqs=_reqs_block(reqs),
                                                       doc=doc.numbered()), "Проверка набора требований")
    verdicts = []
    for key in SET:
        v = (data.get("set_verdicts") or {}).get(key) or {}
        verdicts.append(Verdict(key, str(v.get("status", "na")), str(v.get("comment", ""))))
    rid_ok = {r.rid for r in reqs}
    findings = []
    for f in data.get("findings", []) or []:
        findings.append(Finding(fid="", scope="set", rids=[x for x in f.get("rids", []) or [] if x in rid_ok],
                                criterion=str(f.get("criterion", "set_consistent")),
                                severity=str(f.get("severity", "major")), quote=str(f.get("quote", "")),
                                problem=str(f.get("problem", "")), recommendation=str(f.get("recommendation", "")),
                                question=str(f.get("question", "")),
                                extra_quotes=[str(q) for q in f.get("extra_quotes", []) or []]))
    return verdicts, findings, data.get("coverage", []) or []


# --------------------------------------------------------------------------- шаг 6
def _dedupe(fs: list[Finding]) -> list[Finding]:
    out: list[Finding] = []
    for f in sorted(fs, key=lambda x: (SEVERITY_ORDER.get(x.severity, 3), x.source != "rule")):
        key = re.sub(r"\W+", "", f.quote.lower())[:40]
        dup = next((g for g in out if g.criterion == f.criterion and key and
                    (key in re.sub(r"\W+", "", g.quote.lower()) or re.sub(r"\W+", "", g.quote.lower())[:40] in key)), None)
        if dup:
            for r in f.rids:
                if r not in dup.rids:
                    dup.rids.append(r)
            continue
        out.append(f)
    return out


def critic(doc: Document, findings: list[Finding], llm: LLM) -> tuple[list[Finding], list[Finding]]:
    data = llm.json(prompts.SYSTEM, prompts.CRITIC.format(findings=_findings_block(findings), doc=doc.numbered()),
                    "Агент-критик")
    rev = {r.get("fid"): r for r in data.get("reviews", []) or []}
    kept, dropped = [], []
    for f in findings:
        r = rev.get(f.fid)
        if r and r.get("decision") == "drop" and f.source != "rule":
            f.problem += f" [Критик: {r.get('reason', '')}]"
            dropped.append(f)
            continue
        if r and r.get("severity") in SEVERITY_ORDER:
            f.severity = r["severity"]
        kept.append(f)
    return kept, dropped


# --------------------------------------------------------------------------- шаг 7
def probe(doc: Document, reqs: list[Requirement], findings: list[Finding], llm: LLM):
    data = llm.json(prompts.SYSTEM, prompts.PROBE.format(findings=_findings_block(findings), reqs=_reqs_block(reqs),
                                                         doc=doc.numbered()), "Тест-зонд и уточняющие вопросы")
    tests = [TestCase(f"T-{i:02d}", t.get("rids", []) or [], t.get("title", ""), t.get("given", ""), t.get("when", ""),
                      t.get("then", ""), t.get("status", "ok"), t.get("blocker", ""))
             for i, t in enumerate(data.get("tests", []) or [], 1)]
    order = {"high": 0, "medium": 1, "low": 2}
    qs = sorted(data.get("questions", []) or [], key=lambda q: order.get(q.get("priority"), 3))
    questions = [Question(f"Q-{i:02d}", q.get("priority", "medium"), q.get("question", ""), q.get("why", ""),
                          q.get("rids", []) or [], q.get("options", []) or []) for i, q in enumerate(qs, 1)]
    return tests, questions


def final_verdict(findings: list[Finding], reqs: list[Requirement], tests: list[TestCase], llm: LLM | None):
    crit = [f for f in findings if f.severity == "critical"]
    major = [f for f in findings if f.severity == "major"]
    blocked = [t for t in tests if t.status == "blocked"]
    rule = "Нет" if crit else ("С оговорками" if major else "Да")
    stats = (f"требований {len(reqs)}, замечаний {len(findings)} (критичных {len(crit)}, существенных {len(major)}), "
             f"тестов заблокировано {len(blocked)} из {len(tests)}")
    if llm is None:
        reason = f"Детерминированное правило: {stats}."
        fix = [f"{f.fid} ({', '.join(f.rids) or 'набор'}): {f.recommendation}" for f in (crit + major)[:7]]
        return rule, reason, fix
    data = llm.json(prompts.SYSTEM, prompts.VERDICT.format(stats=stats, findings=_findings_block(crit + major)),
                    "Итоговый вердикт")
    verdict = rule  # правило имеет приоритет: при критичных дефектах — «Нет»
    return verdict, str(data.get("reason", "")), [str(x) for x in data.get("fix_first", [])][:7]


# --------------------------------------------------------------------------- run
def run(path: str, llm: LLM | None, offline: bool = False, strong: LLM | None = None) -> Report:
    strong = strong or llm
    t0 = time.time()
    log: list[str] = []

    def step(msg):
        _say(msg)
        log.append(msg)

    step(f"[1/7] Загрузка документа: {path}")
    doc = load(path)
    step(f"      «{doc.title}», формат {doc.fmt}, строк {len(doc.lines)}")

    step("[2/7] Нарезка документа на требования")
    reqs = extract_offline(doc) if offline or llm is None else extract(doc, llm)
    step(f"      выделено требований: {len(reqs)}")

    step("[3/7] Детерминированные проверки (словарь размытых формулировок, шаблон, REST, единицы)")
    rule_findings = linter.run(doc)
    step(f"      срабатываний правил: {len(rule_findings)}")

    assessments, req_findings, set_verdicts, set_findings, coverage = [], [], [], [], []
    if not offline and llm is not None:
        step("[4/7] Проверка каждого требования по 9 критериям ISO/IEC/IEEE 29148")
        assessments, req_findings = assess(doc, reqs, strong)
        step(f"      замечаний: {len(req_findings)}")
        step("[5/7] Проверка набора требований и трассируемости")
        set_verdicts, set_findings, coverage = assess_set(doc, reqs, strong)
        step(f"      замечаний уровня набора: {len(set_findings)}")
    else:
        step("[4/7] [5/7] Пропущено: офлайн-режим (без LLM)")

    findings = rule_findings + req_findings + set_findings
    verified, unverified = verify_findings(doc, findings, reqs)
    verified = _dedupe(verified)
    for i, f in enumerate(verified, 1):
        f.fid = f"F-{i:02d}"
    step(f"[6/7] Верификация цитат: подтверждено {len(verified)}, без подтверждения {len(unverified)}")
    dropped: list[Finding] = []
    if not offline and llm is not None and verified:
        verified, dropped = critic(doc, verified, llm)
        step(f"      агент-критик: оставлено {len(verified)}, отклонено {len(dropped)}")
    verified.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 3), f.line))
    for i, f in enumerate(verified, 1):
        f.fid = f"F-{i:02d}"

    tests, questions = [], []
    if not offline and llm is not None:
        step("[7/7] Тест-зонд, уточняющие вопросы и итоговый вердикт")
        tests, questions = probe(doc, reqs, verified, strong)
    else:
        step("[7/7] Итоговый вердикт (по правилам)")
        questions = [Question(f"Q-{i:02d}", "high" if f.severity == "critical" else "medium", f.question,
                              f.problem, f.rids) for i, f in enumerate([f for f in verified if f.question], 1)]
    verdict, reason, fix_first = final_verdict(verified, reqs, tests, None if offline else llm)

    return Report(
        doc_title=doc.title, doc_path=str(doc.path), doc_sha256=doc.sha256, doc_format=doc.fmt,
        doc_lines=len(doc.lines), run_at=datetime.now(ALMATY).strftime("%Y-%m-%d %H:%M:%S (UTC+5)"),
        model=((f"анализ: {strong.label}; нарезка/критик/вердикт: {llm.label}" if strong is not llm else llm.label)
               if llm and not offline else "нет (офлайн-режим: только детерминированные проверки)"),
        agent_version=agent_version(), duration_s=round(time.time() - t0, 1),
        llm_calls=sum(x.stats.calls for x in _llms(llm, strong)), llm_cached=sum(x.stats.cached for x in _llms(llm, strong)),
        tokens_in=sum(x.stats.input_tokens for x in _llms(llm, strong)),
        tokens_out=sum(x.stats.output_tokens for x in _llms(llm, strong)),
        requirements=reqs, assessments=assessments, findings=verified, set_verdicts=set_verdicts,
        questions=questions, tests=tests, coverage=coverage, verdict=verdict, verdict_reason=reason,
        fix_first=fix_first, unverified=unverified + dropped, mode="offline" if offline or llm is None else "full",
        pipeline_log=log,
    )


def _llms(a, b):
    return [x for x in dict.fromkeys([a, b]) if x is not None]


def save_json(report: Report, path: Path):
    path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
