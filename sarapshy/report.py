"""Формирование отчёта: Markdown (основной), HTML (для просмотра) и JSON (машиночитаемый)."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from .criteria import INDIVIDUAL, SET, SEVERITY, criterion_name, criterion_ref
from .models import Finding, Report

ICON = {"pass": "✅", "partial": "⚠️", "fail": "❌", "na": "—"}
SEV_ICON = {"critical": "🔴", "major": "🟠", "minor": "🟡"}
PRIO = {"high": "Высокий", "medium": "Средний", "low": "Низкий"}


def _esc(s: str) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ").strip()


def _loc(f: Finding) -> str:
    return f"стр. {f.line}" + (f", {f.section}" if f.section and f.section != "—" else "")


def _finding_md(f: Finding) -> list[str]:
    out = [f"**{f.fid}** {SEV_ICON.get(f.severity, '')} {SEVERITY.get(f.severity, (f.severity,))[0]} · "
           f"{criterion_name(f.criterion)} ({criterion_ref(f.criterion)}) · {_loc(f)}"
           + (" · *правило*" if f.source == "rule" else ""), "",
           f"> «{f.quote}»"]
    for q in f.extra_quotes:
        out.append(f"> «{q}»")
    out += ["", f"- **Проблема:** {f.problem}", f"- **Рекомендация:** {f.recommendation}"]
    if f.question:
        out.append(f"- **Вопрос аналитику:** {f.question}")
    out.append("")
    return out


def quality_index(r: Report) -> int:
    """Индекс качества документа 0–100: штраф за дефекты, нормированный на число требований."""
    w = {"critical": 10, "major": 4, "minor": 1}
    penalty = sum(w.get(f.severity, 1) for f in r.findings)
    n = max(len(r.requirements), 1)
    return max(0, min(100, round(100 - 100 * penalty / (penalty + 4 * n))))


def render_md(r: Report) -> str:
    sev = Counter(f.severity for f in r.findings)
    by_crit = Counter(f.criterion for f in r.findings)
    reqs_with = {rid for f in r.findings for rid in f.rids}
    L: list[str] = []
    L += [f"# Отчёт о проверке требований", "",
          f"**Документ:** {r.doc_title}  ", f"**Агент:** Sarapshy {r.agent_version}  ",
          f"**Индекс качества документа:** {quality_index(r)}/100  ",
          f"**Итог:** {'⛔' if r.verdict == 'Нет' else ('⚠️' if r.verdict.startswith('С') else '✅')} "
          f"**{r.verdict}** — {'начинать разработку и тестирование нельзя' if r.verdict == 'Нет' else ('можно начинать после исправления существенных замечаний' if r.verdict.startswith('С') else 'можно начинать')}", ""]

    # 1. Паспорт
    L += ["## 1. Паспорт прогона", "", "| Параметр | Значение |", "| :--- | :--- |",
          f"| Название документа | {_esc(r.doc_title)} |",
          f"| Файл | `{_esc(r.doc_path)}` ({r.doc_format}, {r.doc_lines} строк) |",
          f"| SHA-256 документа | `{r.doc_sha256[:16]}…` |",
          f"| Дата и время прогона | {r.run_at} |",
          f"| Модель | {_esc(r.model)} |",
          f"| Версия агента | {_esc(r.agent_version)} |",
          f"| Режим | {'полный (LLM + правила + критик + верификатор)' if r.mode == 'full' else 'офлайн (только правила)'} |",
          f"| Вызовов LLM | {r.llm_calls} (+{r.llm_cached} из кэша), токенов {r.tokens_in} → {r.tokens_out} |",
          f"| Длительность | {r.duration_s} с |",
          f"| Стандарты | ISO/IEC/IEEE 29148:2018 п. 5.2.5, 5.2.6; IEEE Std 830-1998 п. 4.3 |", ""]

    # 2. Нарезка
    L += ["## 2. Как агент нарезал требования", "",
          "Идентификаторы R-xx присвоены агентом; в колонке «В документе» — исходный идентификатор или раздел. "
          "Цитата проверена по тексту документа.", "",
          "| ID в отчёте | ID в документе | Строки | Раздел | Краткая формулировка | Цитата |",
          "| :--- | :--- | :--- | :--- | :--- | :--- |"]
    for q in r.requirements:
        lines = f"{q.line_start}" if q.line_start == q.line_end else f"{q.line_start}–{q.line_end}"
        L.append(f"| {q.rid} | {_esc(q.doc_id)} | {lines} | {_esc(q.section)} | {_esc(q.summary)} | «{_esc(q.quote[:160])}» |")
    L.append("")

    # 3. Проверка каждого требования
    L += ["## 3. Проверка каждого требования", "",
          "Критерии ISO/IEC/IEEE 29148 п. 5.2.5: " + ", ".join(f"{v[0]}" for v in INDIVIDUAL.values()) + ".",
          "Обозначения: ✅ выполнено · ⚠️ частично · ❌ нарушено · — неприменимо.", ""]
    if r.assessments:
        keys = list(INDIVIDUAL)
        L += ["### 3.1. Сводная матрица", "",
              "| ID | " + " | ".join(INDIVIDUAL[k][0] for k in keys) + " |",
              "| :--- | " + " | ".join(":---:" for _ in keys) + " |"]
        for a in r.assessments:
            m = {v.criterion: v.status for v in a.verdicts}
            L.append(f"| {a.rid} | " + " | ".join(ICON.get(m.get(k, 'na'), '—') for k in keys) + " |")
        L.append("")
    L += ["### 3.2. Замечания по требованиям", ""]
    amap = {a.rid: a for a in r.assessments}
    for q in r.requirements:
        fs = [f for f in r.findings if f.scope == "req" and q.rid in f.rids]
        a = amap.get(q.rid)
        bad = [v for v in (a.verdicts if a else []) if v.status in ("fail", "partial")]
        if not fs and not bad:
            continue
        L += [f"#### {q.rid} · {q.doc_id}", "", f"> «{q.quote}» (стр. {q.line_start})", ""]
        if bad:
            L.append("Оценка: " + "; ".join(f"{ICON[v.status]} {criterion_name(v.criterion)} — {v.comment}" for v in bad))
            L.append("")
        for f in fs:
            L += _finding_md(f)
    ok = [q.rid for q in r.requirements if q.rid not in reqs_with and
          not any(v.status in ("fail", "partial") for v in (amap[q.rid].verdicts if q.rid in amap else []))]
    if ok:
        L += [f"Без замечаний: {', '.join(ok)}.", ""]

    # 4. Набор
    L += ["## 4. Проверка всего набора требований", ""]
    if r.set_verdicts:
        L += ["| Критерий | Источник | Оценка | Комментарий |", "| :--- | :--- | :---: | :--- |"]
        for v in r.set_verdicts:
            L.append(f"| {SET[v.criterion][0]} | {SET[v.criterion][1]} | {ICON.get(v.status, '—')} | {_esc(v.comment)} |")
        L.append("")
    sfs = [f for f in r.findings if f.scope == "set"]
    if sfs:
        L += ["### 4.1. Замечания уровня набора (противоречия, пропуски, расхождения)", ""]
        for f in sfs:
            L += _finding_md(f)
    if r.coverage:
        L += ["### 4.2. Трассируемость: функциональные требования ↔ критерии приёмки", "",
              "| Требование | Покрыто критериями приёмки | Чего не хватает |", "| :--- | :--- | :--- |"]
        for c in r.coverage:
            cov = ", ".join(c.get("covered_by", []) or []) or "❌ не покрыто"
            L.append(f"| {_esc(c.get('doc_id', ''))} | {_esc(cov)} | {_esc(c.get('gaps', ''))} |")
        L.append("")

    # 5. Вопросы
    if r.questions:
        L += ["## 5. Уточняющие вопросы к аналитику и владельцу продукта", "",
              "Без ответов на эти вопросы требования нельзя однозначно реализовать или проверить.", "",
              "| № | Приоритет | Вопрос | Зачем нужен ответ | Требования | Варианты ответа |",
              "| :--- | :--- | :--- | :--- | :--- | :--- |"]
        for q in r.questions:
            L.append(f"| {q.qid} | {PRIO.get(q.priority, q.priority)} | {_esc(q.question)} | {_esc(q.why)} | "
                     f"{', '.join(q.rids)} | {_esc('; '.join(q.options))} |")
        L.append("")

    # 6. Тест-зонд
    if r.tests:
        blocked = [t for t in r.tests if t.status == "blocked"]
        L += ["## 6. Тест-зонд: можно ли написать тесты по документу", "",
              f"Агент попытался вывести ожидаемый результат для {len(r.tests)} тест-кейсов. "
              f"**Заблокировано {len(blocked)}** — ожидаемый результат нельзя определить по тексту документа.", "",
              "| № | Требования | Сценарий | Дано | Действие | Ожидаемый результат | Статус |",
              "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |"]
        for t in r.tests:
            st = "✅ однозначно" if t.status == "ok" else f"⛔ заблокирован: {_esc(t.blocker)}"
            L.append(f"| {t.tid} | {', '.join(t.rids)} | {_esc(t.title)} | {_esc(t.given)} | {_esc(t.when)} | "
                     f"{_esc(t.then)} | {st} |")
        L.append("")

    # 7. Сводка
    crit = [f for f in r.findings if f.severity == "critical"]
    L += ["## 7. Сводка", "", "| Показатель | Значение |", "| :--- | :--- |",
          f"| Индекс качества документа (0–100) | {quality_index(r)} |",
          f"| Требований выделено | {len(r.requirements)} |",
          f"| Требований с замечаниями | {len(reqs_with)} |",
          f"| Замечаний всего (подтверждённых цитатой) | {len(r.findings)} |",
          f"| 🔴 Критичных | {sev.get('critical', 0)} |",
          f"| 🟠 Существенных | {sev.get('major', 0)} |",
          f"| 🟡 Незначительных | {sev.get('minor', 0)} |",
          f"| Отклонено критиком / без подтверждения | {len(r.unverified)} |"]
    if r.tests:
        L.append(f"| Тест-кейсов заблокировано | {sum(t.status == 'blocked' for t in r.tests)} из {len(r.tests)} |")
    L += ["", "**Нарушения по критериям:** " + ", ".join(f"{criterion_name(k)} — {v}" for k, v in by_crit.most_common()), ""]
    if crit:
        L += ["**Критичные дефекты** (непроверяемые, противоречивые, неполные или ошибочные формулировки):", ""]
        for f in crit:
            L.append(f"- **{f.fid}** ({', '.join(f.rids) or 'набор'}, стр. {f.line}) — {criterion_name(f.criterion)}: {f.problem}")
        L.append("")

    # 8. Итог
    L += ["## 8. Итог", "",
          f"**Можно ли начинать разработку и тестирование: {r.verdict}.**", "", r.verdict_reason, "",
          "**Исправить в первую очередь:**", ""]
    L += [f"{i}. {x}" for i, x in enumerate(r.fix_first, 1)]
    L.append("")

    if r.unverified:
        L += ["## Приложение A. Отклонённые замечания", "",
              "Замечания, которые агент-критик признал ложными/дублями, или чья цитата не найдена в документе "
              "(защита от галлюцинаций). В выводы не входят.", ""]
        for f in r.unverified:
            L.append(f"- {', '.join(f.rids) or 'набор'} · {criterion_name(f.criterion)} · «{_esc(f.quote[:120])}» — {_esc(f.problem[:240])}")
        L.append("")
    L += ["## Приложение B. Как работал агент", "", "```text", *r.pipeline_log, "```", ""]
    return "\n".join(L)


CSS = """
body{font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;max-width:1180px;margin:32px auto;padding:0 24px;color:#1d2433;line-height:1.55;background:#fafbfc}
h1{font-size:30px;border-bottom:3px solid #0b6e4f;padding-bottom:8px}h2{margin-top:40px;color:#0b6e4f;border-bottom:1px solid #d7dde5;padding-bottom:4px}
h3{margin-top:26px}h4{margin:22px 0 6px;color:#24324a}
table{border-collapse:collapse;width:100%;margin:10px 0 18px;font-size:14px;background:#fff}
th,td{border:1px solid #d7dde5;padding:6px 8px;vertical-align:top;text-align:left}th{background:#eef2f6}
blockquote{margin:8px 0;padding:6px 14px;border-left:4px solid #0b6e4f;background:#eef7f3;color:#24324a}
code{background:#eef2f6;padding:1px 4px;border-radius:4px}pre{background:#1d2433;color:#e6edf3;padding:14px;border-radius:8px;overflow:auto}
li{margin:3px 0}
"""


def render_html(md_text: str, title: str) -> str:
    import markdown

    body = markdown.markdown(md_text, extensions=["tables", "fenced_code", "sane_lists"])
    return (f"<!doctype html><html lang='ru'><head><meta charset='utf-8'><title>{title}</title>"
            f"<style>{CSS}</style></head><body>{body}</body></html>")


def write_all(r: Report, out_path: Path) -> list[Path]:
    from .pipeline import save_json

    out_path.parent.mkdir(parents=True, exist_ok=True)
    md = render_md(r)
    files = []
    if out_path.suffix.lower() == ".html":
        out_path.write_text(render_html(md, "Отчёт Sarapshy"), encoding="utf-8")
        files.append(out_path)
        md_path = out_path.with_suffix(".md")
    else:
        md_path = out_path if out_path.suffix else out_path.with_suffix(".md")
    md_path.write_text(md, encoding="utf-8")
    files.append(md_path)
    html_path = md_path.with_suffix(".html")
    if html_path not in files:
        html_path.write_text(render_html(md, "Отчёт Sarapshy"), encoding="utf-8")
        files.append(html_path)
    json_path = md_path.with_suffix(".json")
    save_json(r, json_path)
    files.append(json_path)
    return files
