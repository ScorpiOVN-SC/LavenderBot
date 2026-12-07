from __future__ import annotations
import json, os, re


def validate_answer(question_type: str, raw_value: str, choices=None):
    raw = raw_value or ''
    kind = question_type or 'text'
    if kind == 'text':
        value = raw.strip(); ok = len(value) > 0
        return ok, value, '' if ok else 'Ответ не может быть пустым'
    if kind == 'number':
        value = raw
        if not re.fullmatch(r'[0-9]+', value): return False, None, 'Введите число (только цифры)'
        number = int(value)
        minimum = int(os.getenv('ANSWER_NUMBER_MIN', '0'))
        maximum = int(os.getenv('ANSWER_NUMBER_MAX', '999'))
        if not minimum <= number <= maximum: return False, None, f'Число должно быть от {minimum} до {maximum}'
        return True, number, ''
    if kind == 'nick':
        value = raw
        if not re.fullmatch(r'[A-Za-z0-9_]{3,16}', value):
            return False, None, 'Ник: 3-16 символов, только латиница, цифры, _'
        return True, value, ''
    if kind == 'choice':
        value = raw.strip()
        if isinstance(choices, str):
            try: choices = json.loads(choices)
            except Exception: choices = []
        choices = choices or []
        if value not in choices: return False, None, 'Выберите вариант из списка'
        return True, value, ''
    return False, None, 'Неизвестный тип вопроса'


def validate_application_answers(questions, answers):
    """Validate every configured question; return (normalized_answers, errors)."""
    normalized = dict(answers or {})
    errors = []
    for question in questions:
        key = question['question_key']
        raw = normalized.get(key)
        if raw is None or str(raw).strip() == '':
            errors.append(f"• {question['question_text']}: не заполнен")
            continue
        ok, value, error = validate_answer(question['question_type'] or 'text', str(raw), question['choices'])
        if not ok:
            errors.append(f"• {question['question_text']}: {error or 'неверный формат'}")
        else:
            normalized[key] = value
    return normalized, errors
