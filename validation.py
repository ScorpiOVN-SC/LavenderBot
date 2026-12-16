from __future__ import annotations
import json, os, re, html


def normalize_choices(choices):
    """Return clean display labels from stored choices (including legacy button objects)."""
    if isinstance(choices, str):
        try:
            choices = json.loads(choices)
        except (TypeError, ValueError):
            choices = [line.strip() for line in choices.splitlines()]
    if not isinstance(choices, (list, tuple)):
        return []
    result = []
    for item in choices:
        value = item
        if isinstance(item, dict):
            value = next((item.get(k) for k in ('text', 'label', 'title', 'value', 'name', 'caption', 'button_text', 'html')
                          if isinstance(item.get(k), (str, int, float)) and str(item.get(k)).strip()), '')
        elif not isinstance(item, (str, int, float)):
            # Some legacy records accidentally stored a DOM button instead of its label.
            value = getattr(item, 'text', '') or getattr(item, 'textContent', '')
        label = str(value).strip() if value is not None else ''
        # For legacy records such as {"html": "<button>Yes</button>"}, keep only visible text.
        if re.search(r'</?(?:button|span|div|a|strong|em|p)\b', label, re.I):
            label = re.sub(r'<[^>]*>', ' ', label)
            label = html.unescape(re.sub(r'\s+', ' ', label)).strip()
        if re.fullmatch(r'(?:\[object\s+[^]]+\]|object\s+(?:html\s*)?button|htmlbuttonelement)', label, re.I):
            continue
        if not label or re.fullmatch(r'\[object\s+[^]]+\]', label, re.I):
            continue
        if label not in result:
            result.append(label[:64])
    return result


def validate_answer(question_type: str, raw_value: str, choices=None):
    raw = raw_value or ''
    kind = (question_type or 'text').strip().lower()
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
        choices = normalize_choices(choices)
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
            errors.append(f"— {question['question_text']}: не заполнен")
            continue
        ok, value, error = validate_answer(question['question_type'] or 'text', str(raw), question['choices'])
        if not ok:
            errors.append(f"— {question['question_text']}: {error or 'неверный формат'}")
        else:
            normalized[key] = value
    return normalized, errors
