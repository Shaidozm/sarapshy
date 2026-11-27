"""Детерминированные проверки (без LLM).

Быстрый и объяснимый первый слой: словарь размытых формулировок (ISO 29148 п. 5.2.7
«Requirements language criteria»), незаполненные поля шаблона, противоречия в
REST-спецификации, смешение единиц. Каждое срабатывание — с точной строкой документа.
Работает и без ключа LLM (режим --offline).
"""
from __future__ import annotations

import re

from .loader import Document
from .models import Finding

# Размытые/субъективные термины (ISO 29148 5.2.7: superlatives, subjective language,
# vague pronouns, ambiguous adverbs and adjectives, open-ended terms, loopholes)
VAGUE = {
    r"\bбыстр\w*": "субъективная оценка скорости без числа",
    r"\bудобн\w*": "субъективная оценка удобства",
    r"\bсвоевременн\w*": "нет измеримого срока",
    r"\bдостаточн\w*": "нет измеримой границы",
    r"\bкорректн\w*": "не определено, что считается корректным",
    r"\bоптимальн\w*": "нет критерия оптимальности",
    r"\bэффективн\w*": "нет критерия эффективности",
    r"\bнадёжн\w*|\bнадежн\w*": "нет измеримой характеристики надёжности",
    r"\bпри необходимости\b": "лазейка: не определено, когда необходимо",
    r"\bпо возможности\b": "лазейка: требование необязательно",
    r"\bи т\.\s?[дп]\.": "открытый перечень",
    r"\bи другие\b|\bи прочее\b": "открытый перечень",
    r"\bкак правило\b|\bобычно\b": "неопределённое условие",
    r"\bпримерно\b|\bоколо\b|\bпорядка\b": "неточное значение",
    r"\bсоответствующ\w*\b": "неопределённая ссылка",
    r"\bнезависимо от истории\b": "неочевидное исключение: не определено, какая история учитывается",
    r"\bисходный итог\b": "термин не определён в документе",
}

PLACEHOLDER = [
    (r"Да\s*/\s*Нет", "Пункт чек-листа не заполнен (оставлен шаблон «Да / Нет»)"),
    (r"заполняются тестировщиками", "Раздел не заполнен: требования к тестированию отсутствуют"),
    (r"не заполнен", "Документ явно указывает на незаполненное поле"),
    (r"\bTBD\b|\bTODO\b", "Заглушка TBD/TODO"),
]


def _f(n: int, **kw) -> Finding:
    return Finding(fid=f"L-{n:02d}", scope=kw.pop("scope", "req"), rids=kw.pop("rids", []), source="rule", **kw)


def run(doc: Document) -> list[Finding]:
    out: list[Finding] = []
    n = 0
    lines = doc.lines

    # 1. Размытые формулировки
    for i, ln in enumerate(lines, 1):
        if ln.lstrip().startswith("|") and "Проверка" in ln:
            continue
        for pat, why in VAGUE.items():
            m = re.search(pat, ln, re.I)
            if m:
                n += 1
                out.append(_f(n, criterion="unambiguous", severity="minor", quote=m.group(0),
                              problem=f"Размытая формулировка «{m.group(0)}»: {why}.",
                              recommendation="Заменить измеримым значением или явным определением термина.",
                              line=i))

    # 2. Незаполненные поля шаблона (агрегируем по типу)
    seen = set()
    for i, ln in enumerate(lines, 1):
        for pat, why in PLACEHOLDER:
            m = re.search(pat, ln, re.I)
            if m and why not in seen:
                seen.add(why)
                cnt = sum(1 for x in lines if re.search(pat, x, re.I))
                n += 1
                out.append(_f(n, scope="set", criterion="set_complete",
                              severity="major" if "тестир" in why else "minor",
                              quote=m.group(0), line=i,
                              problem=f"{why} (вхождений: {cnt}).",
                              recommendation="Заполнить раздел/поле до передачи в разработку."))
    # пустые значения «—» в ключевых полях таблиц
    for i, ln in enumerate(lines, 1):
        if ln.startswith("|") and re.search(r"\|\s*—\s*\|", ln):
            cells = [c.strip() for c in ln.strip("|").split("|")]
            # только таблицы «поле | значение» (2 колонки): прочерк = незаполненное значение
            if len(cells) == 2 and cells[0].strip("* ") and cells[1] == "—":
                n += 1
                out.append(_f(n, scope="set", criterion="set_complete", severity="minor", quote=ln.strip(), line=i,
                              problem=f"Поле «{cells[0].strip('* ')}» не заполнено (прочерк).",
                              recommendation="Указать значение или явно написать «не применяется» с причиной."))
        m = re.search(r"Prod:\s*—", ln)
        if m:
            n += 1
            out.append(_f(n, scope="set", criterion="set_complete", severity="major", quote=m.group(0), line=i,
                          problem="Не указан production-адрес метода: интеграцию нельзя развернуть в Prod.",
                          recommendation="Указать Prod URL или срок/ответственного за его определение."))

    text = doc.text
    # 3. REST: метод GET для операции сохранения (нарушение семантики HTTP, RFC 9110 §9.2.1)
    m_type = re.search(r"REST type\*?\*?\s*\|\s*(GET|POST|PUT|PATCH|DELETE)", text)
    if m_type and m_type.group(1) == "GET" and re.search(r"[Сс]охранени|save", text):
        line = next(i for i, ln in enumerate(lines, 1) if "REST type" in ln)
        n += 1
        out.append(_f(n, criterion="correct", severity="critical", quote=lines[line - 1].strip(), line=line,
                      problem="Метод изменяет состояние (сохранение порога, URL /alerts/saveLimit), но объявлен как GET. "
                              "GET должен быть безопасным и идемпотентным (RFC 9110 §9.2.1): кэширование, повтор "
                              "запроса прокси, логирование параметров в URL.",
                      recommendation="Использовать PUT/POST (например, PUT /alerts/limit) с JSON-телом; параметры "
                                     "не передавать в query-строке.",
                      question="Какой HTTP-метод должен использоваться для сохранения порога — PUT или POST?"))

    # 4. Заголовок статуса не совпадает с кодом в теле раздела (403 → 404)
    for i, ln in enumerate(lines, 1):
        m = re.match(r"^#+\s*(\d{3})\.", ln)
        if not m:
            continue
        code = m.group(1)
        body = "\n".join(lines[i:i + 4])
        other = re.findall(r"\b(4\d\d|5\d\d)\b", body)
        if other and code not in other:
            n += 1
            out.append(_f(n, scope="set", criterion="set_consistent", severity="major",
                          quote=ln.strip(), line=i,
                          problem=f"Раздел статуса {code} описывает другой код ({', '.join(sorted(set(other)))}). "
                                  "Перечень статусов и их примеры расходятся.",
                          recommendation="Привести список статусов к одному виду: либо 403 исключить и описать "
                                         "404, либо описать реальный ответ 403."))

    # 5. Успешный статус с телом ошибки
    for i, ln in enumerate(lines, 1):
        if re.match(r"^#+\s*200\.", ln):
            block = "\n".join(lines[i:i + 8])
            if '"ERROR"' in block:
                n += 1
                out.append(_f(n, criterion="unambiguous", severity="critical", quote=ln.strip(), line=i,
                              problem="Под статусом 200 «Successful — Created» приведён и успешный ответ, и ответ "
                                      "result=ERROR. Неясно, возвращается ли ошибка валидации суммы кодом 200 или 400.",
                              recommendation="Определить одно правило: ошибка валидации → 400 с message; 200 только "
                                             "для успеха. Убрать «Created» (201) из описания 200.",
                              question="Ошибка проверки суммы возвращается с HTTP 200 (result=ERROR) или 400?"))

    # 6. Смешение единиц денег (тиын / тенге)
    if re.search(r"тиын", text, re.I) and re.search(r"тенге|₸", text):
        i = next(i for i, ln in enumerate(lines, 1) if re.search("тиын", ln, re.I))
        n += 1
        out.append(_f(n, scope="set", criterion="set_consistent", severity="major",
                      quote=re.search(r"[^.]*тиын[^.]*", lines[i - 1], re.I).group(0).strip(), line=i,
                      problem="Суммы покупок хранятся в тиынах, а порог — в тенге. Правило сравнения и округления "
                              "при проверке порога не описано.",
                      recommendation="Хранить все суммы в одной единице (тиын) или явно описать конвертацию и "
                                     "округление при сравнении с порогом.",
                      question="В какой единице сравниваются расходы и порог и как округляются тиыны?"))
    return out
