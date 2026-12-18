#!/usr/bin/env python3
"""Отметить результат по человеку из журнала: созвон, интервью, оффер, отказ.

Бот видит, кто ответил на письмо, но не видит, что было дальше. Эти отметки
владелец ставит сам; сводка прогона и `--stats` считают по ним, какие
направления и типы контактов реально ведут к работе.

Запуск:
  python outcome.py <профиль или слаг> <этап> [заметка]
      этап: call/созвон, interview/интервью, offer/оффер, rejected/отказ
  python outcome.py --stats
"""
import sys

import logger


def main(argv) -> int:
    if argv[:1] == ["--stats"]:
        if not logger.get_outcomes():
            print("Результатов пока не отмечено.")
        logger.print_outcomes()
        return 0
    if len(argv) < 2:
        print(__doc__.strip(), file=sys.stderr)
        return 1
    who, stage, note = argv[0], argv[1], " ".join(argv[2:])
    try:
        job = logger.record_outcome(who, stage, note)
    except ValueError as e:
        print(f"Не записано: {e}", file=sys.stderr)
        return 1
    ru = logger.OUTCOME_STAGES[logger._OUTCOME_ALIASES.get(stage.lower(), stage.lower())]
    # имя человека не печатаем лишний раз: достаточно компании и вакансии
    print(f"Записано: {ru} — {job['company']}, {job['title']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
