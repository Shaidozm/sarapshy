"""CLI: python -m sarapshy <файл требований> <файл отчёта> [опции]"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(
        prog="sarapshy",
        description="Sarapshy — AI-агент статической проверки требований (ISO/IEC/IEEE 29148, IEEE 830).")
    p.add_argument("input", help="путь к документу требований (.md, .txt, .pdf, .docx)")
    p.add_argument("output", nargs="?", default="reports/report.md",
                   help="путь к файлу отчёта (.md; рядом создаются .html и .json). По умолчанию reports/report.md")
    p.add_argument("--model", help="модель LLM (по умолчанию из .env, иначе gemini-3.5-flash-lite)")
    p.add_argument("--strong-model", help="модель для шагов анализа (по умолчанию GEMINI_STRONG_MODEL из .env)")
    p.add_argument("--provider", choices=["gemini", "openai"], help="провайдер LLM (по умолчанию gemini)")
    p.add_argument("--offline", action="store_true", help="без LLM: только детерминированные проверки")
    p.add_argument("--no-cache", action="store_true", help="не использовать кэш ответов LLM")
    p.add_argument("--fail-on", choices=["critical", "major"], help="quality gate для CI/CD: код выхода 4, "
                   "если в документе есть дефекты этого уровня или выше")
    p.add_argument("--quiet", action="store_true", help="меньше вывода")
    a = p.parse_args(argv)

    from dotenv import load_dotenv

    load_dotenv()
    from . import pipeline, report
    from .llm import LLMError, from_env, strong_from_env

    llm = strong = None
    if not a.offline:
        try:
            llm = from_env(a.model, a.provider, use_cache=not a.no_cache, verbose=not a.quiet)
            strong = strong_from_env(llm, a.strong_model)
        except LLMError as e:
            print(f"Ошибка: {e}\nСкопируйте .env.example в .env и укажите ключ, либо запустите с --offline.",
                  file=sys.stderr)
            return 2
    print(f"Sarapshy · модель: {llm.label if llm else 'офлайн'}" + (f", анализ: {strong.label}" if strong and strong is not llm else ""))
    try:
        rep = pipeline.run(a.input, llm, offline=a.offline, strong=strong)
    except LLMError as e:
        print(f"Ошибка LLM: {e}", file=sys.stderr)
        return 3
    files = report.write_all(rep, Path(a.output))
    crit = sum(f.severity == "critical" for f in rep.findings)
    print(f"\nГотово за {rep.duration_s} с. Требований: {len(rep.requirements)}, замечаний: {len(rep.findings)} "
          f"(критичных {crit}). Итог: {rep.verdict}.")
    for f in files:
        print(f"  отчёт: {f}")
    if a.fail_on:
        levels = ["critical"] if a.fail_on == "critical" else ["critical", "major"]
        if any(f.severity in levels for f in rep.findings):
            print(f"Quality gate: найдены дефекты уровня {a.fail_on} — код выхода 4.")
            return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
