"""Telegram Mini App: HTTP server + JSON API running inside the bot process.

The API logic (``dispatch``) is plain async Python with no aiohttp dependency;
``create_app`` is only a thin HTTP wrapper. Every request is authenticated with
Telegram's signed ``initData`` and every permission is checked here on the
server - the front-end is never trusted.
"""
from __future__ import annotations
import hashlib, hmac, json, logging, re, time, urllib.parse
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import auth
import settings_store as S
from db import execute, transaction
from validation import validate_application_answers, normalize_choices

log = logging.getLogger('lavender.webapp')
STATIC_DIR = Path(__file__).resolve().parent / 'webapp_static'
H: SimpleNamespace | None = None  # helpers from main.py (bind())


def bind(**helpers) -> None:
    global H
    H = SimpleNamespace(**helpers)


class ApiError(Exception):
    def __init__(self, message: str, code: str = 'bad_request', status: int = 400):
        super().__init__(message); self.message, self.code, self.status = message, code, status


# ------------------------------------------------------------------ auth
def verify_init_data(init_data: str, bot_token: str, max_age: int = 86400, now: float | None = None) -> dict | None:
    """Validate Telegram WebApp initData (HMAC-SHA256 with key HMAC('WebAppData', token))."""
    if not init_data or not bot_token:
        return None
    try:
        pairs = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received = pairs.pop('hash', None)
    if not received:
        return None
    check = '\n'.join(f'{k}={pairs[k]}' for k in sorted(pairs))
    secret = hmac.new(b'WebAppData', bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        return None
    try:
        age = (now if now is not None else time.time()) - int(pairs.get('auth_date', '0'))
        if age > max_age or age < -300:
            return None
        user = json.loads(pairs.get('user', ''))
        if not isinstance(user, dict) or not isinstance(user.get('id'), int):
            return None
    except (ValueError, TypeError):
        return None
    return user


_hits: dict[int, deque] = defaultdict(deque)


def rate_ok(uid: int, now: float | None = None, limit: int = 40, window: float = 10.0) -> bool:
    now = time.monotonic() if now is None else now
    q = _hits[uid]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


# ------------------------------------------------------------------ helpers
def _name(uid: int, fallback: str | None = None) -> str:
    return H.person_name(int(uid), fallback)


def _app(uid: int):
    return execute('SELECT * FROM applications WHERE user=?', (uid,), one=True)


def _questions():
    return execute("SELECT question_key,question_text,display_text,COALESCE(question_type,'text') question_type,choices FROM questions ORDER BY order_num,id", all=True) or []


def _choices(raw) -> list[str]:
    return normalize_choices(raw)


def _s(data: dict, key: str, maxlen: int = 3500, required: bool = True) -> str:
    v = data.get(key)
    v = '' if v is None else str(v).strip()
    if required and not v:
        raise ApiError('Поле не заполнено')
    if len(v) > maxlen:
        raise ApiError('Слишком длинное значение')
    return v


def _uid_arg(data: dict, key: str = 'uid') -> int:
    try:
        return int(data.get(key))
    except (TypeError, ValueError):
        raise ApiError('Некорректный ID')


def _applications_open() -> bool:
    r = execute('SELECT is_open FROM applications_settings LIMIT 1', one=True)
    return bool(r['is_open']) if r else True


def build_allowed(uid: int) -> bool:
    if auth.is_admin(uid):
        return True
    if execute('SELECT 1 FROM blacklist WHERE user_id=?', (uid,), one=True):
        return False
    r = _app(uid)
    return bool(r and r['state'] == 'applied')


# ------------------------------------------------------------------ user endpoints
async def me(uid, user, data):
    r = _app(uid)
    blacklisted = bool(execute('SELECT 1 FROM blacklist WHERE user_id=?', (uid,), one=True))
    raw_state = r['state'] if r else 'created'
    retry_available = bool(not blacklisted and r and ((raw_state == 'canceled' and r['reviewed_by']) or (raw_state == 'created' and r['comment'] and r['reviewed_by'])))
    state = 'blocked' if blacklisted else ('created' if raw_state == 'canceled' and retry_available else raw_state)
    is_admin = auth.is_admin(uid)
    first = (user.get('first_name') or '').strip()
    out = {
        'user': {'id': uid, 'name': _name(uid, first) if first else _name(uid), 'is_admin': is_admin, 'is_main': auth.is_main_admin(uid)},
        'state': state, 'comment': r['comment'] if r else None, 'retry_available': retry_available,
        'applications_open': _applications_open(), 'build_available': build_allowed(uid), 'blacklisted': blacklisted,
        'has_video': bool(S.video_for('server')),
    }
    key = 'admin_welcome_text' if is_admin else 'welcome_text'
    pending = execute("SELECT COUNT(*) n FROM applications WHERE state='sended'", one=True)['n']
    out['welcome'] = H.get_text(key, name=out['user']['name'], count=pending)
    if is_admin:
        out['pending'] = pending
    if r and (state in ('applied', 'canceled', 'canceled_final') or retry_available):
        reviewer, at = H.reviewer_for_application(r)
        out['reviewer'] = _name(reviewer) if reviewer else None
        out['reviewed_at'] = at
    return out


async def server(uid, user, data):
    return {'text': H.get_text('server_info_text'), 'has_video': bool(S.video_for('server')), 'video_url': S.get('video.url') or '', 'rules_url': S.get('server.rules_url')}


async def server_video(uid, user, data):
    video = S.video_for('server')
    if not video:
        raise ApiError('Видео не задано', 'not_found', 404)
    await H.send_item(uid, dict(video, type='video'))
    return {'ok': True}


async def application(uid, user, data):
    if auth.is_admin(uid):
        raise ApiError('Администраторы не подают заявки', 'forbidden', 403)
    if execute('SELECT 1 FROM blacklist WHERE user_id=?', (uid,), one=True):
        raise ApiError('Подача заявки недоступна. Обратитесь к администрации.', 'forbidden', 403)
    r = _app(uid)
    state = r['state'] if r else 'created'
    retry_available = bool(r and ((state == 'canceled' and r['reviewed_by']) or (state == 'created' and r['comment'] and r['reviewed_by'])))
    if state == 'canceled' and retry_available:
        state = 'created'
    try:
        saved = {} if retry_available else (json.loads(r['answers'] or '{}') if r else {})
    except (TypeError, ValueError):
        saved = {}
    return {'state': state, 'open': _applications_open(), 'answers': saved, 'retry_available': retry_available,
            'questions': [{'key': q['question_key'], 'text': q['question_text'], 'type': (q['question_type'] or 'text').strip().lower(),
                           'choices': _choices(q['choices'])} for q in _questions()]}


async def submit(uid, user, data):
    if auth.is_admin(uid):
        raise ApiError('Администраторы не подают заявки', 'forbidden', 403)
    if execute('SELECT 1 FROM blacklist WHERE user_id=?', (uid,), one=True):
        raise ApiError('Подача заявки недоступна. Обратитесь к администрации.', 'forbidden', 403)
    if not _applications_open():
        raise ApiError(H.get_text('applications_closed_text'), 'closed', 403)
    if await H.is_chat_member(uid):
        raise ApiError('Вы уже являетесь участником чата. Подача заявки недоступна.', 'member', 409)
    r = _app(uid)
    if r and r['state'] not in ('created', 'canceled'):
        raise ApiError('Заявка уже отправлена или обработана.', 'conflict', 409)
    answers = data.get('answers')
    if not isinstance(answers, dict):
        raise ApiError('Нет ответов')
    qs = _questions()
    if not qs:
        raise ApiError('Анкета пока не настроена. Попробуйте позже.', 'unavailable', 503)
    clean = {str(k): ('' if v is None else str(v)) for k, v in answers.items() if isinstance(v, (str, int, float))}
    normalized, errors = validate_application_answers(qs, clean)
    if errors:
        raise ApiError('\n'.join(errors), 'invalid')
    if not r:
        execute("INSERT OR IGNORE INTO applications(user,tag,state,answers) VALUES(?,?,'created','{}')", (uid, user.get('username')))
    n = execute("UPDATE applications SET state='sended',answers=?,tag=?,created_at=CURRENT_TIMESTAMP,comment=NULL,reviewed_by=NULL,reviewed_at=NULL,join_notice_status='pending',join_notice_at=NULL WHERE user=? AND state IN ('created','canceled')",
                (json.dumps(normalized, ensure_ascii=False), user.get('username'), uid))
    if n != 1:
        raise ApiError('Заявка уже отправлена или обработана.', 'conflict', 409)
    await H.notify_new_application(uid)
    return {'ok': True, 'message': H.get_text('application_sent_text')}


async def invite(uid, user, data):
    r = _app(uid)
    if not r or r['state'] != 'applied':
        raise ApiError('Ссылка доступна только после одобрения заявки.', 'forbidden', 403)
    link = await H.user_invite_link(uid)
    if not link:
        raise ApiError('Ссылка пока недоступна. Обратитесь к администрации.', 'unavailable', 503)
    return {'link': link}


def _build_view() -> dict:
    return {
        'question': S.text_or('build.q_text'),
        'btn_license': S.get('build.btn_license') or S.default('build.btn_license'),
        'btn_pirate': S.get('build.btn_pirate') or S.default('build.btn_pirate'),
        'btn_help': S.get('build.btn_help') or S.default('build.btn_help'),
        'help_url': S.get('build.help_url') if S.validate_url(S.get('build.help_url') or '')[0] else '',
        'pirate': {'text': S.text_or('build.pirate_text'), 'btn': S.get('build.pirate_btn') or S.default('build.pirate_btn'),
                   'url': S.get('build.pirate_url') if S.validate_url(S.get('build.pirate_url') or '')[0] else '',
                   'files': len(S.files('build.pirate_files'))},
        'license': {'text': S.text_or('build.license_text'),
                    'files': len(S.files('build.license_files')) + (1 if S.one_file('build.license_file') else 0)},
    }


async def build(uid, user, data):
    if not build_allowed(uid):
        raise ApiError('Сборка доступна после одобрения заявки.', 'forbidden', 403)
    return _build_view()


async def build_send(uid, user, data):
    """Deliver the build files to the user's chat with the bot (by file_id, no re-upload)."""
    if not build_allowed(uid):
        raise ApiError('Сборка доступна после одобрения заявки.', 'forbidden', 403)
    branch = data.get('branch')
    if branch == 'pirate':
        items = S.files('build.pirate_files')
    elif branch == 'license':
        pack = S.one_file('build.license_file')
        items = ([dict(pack, type='document')] if pack else []) + S.files('build.license_files')
    else:
        raise ApiError('Неизвестная ветка')
    sent = 0
    for item in items:
        try:
            await H.send_item(uid, item); sent += 1
        except Exception:
            log.exception('build_send failed for %s', uid)
    if items and not sent:
        raise ApiError('Не удалось отправить файлы. Напишите боту /start и повторите.', 'unavailable', 502)
    return {'sent': sent}


# ------------------------------------------------------------------ admin endpoints
def _card_row(r) -> dict:
    return {'uid': r['user'], 'name': _name(r['user']), 'state': r['state'], 'created_at': r['created_at'], 'locked_by': (_name(r['locked_by']) if 'locked_by' in r.keys() and r['locked_by'] else None)}


async def a_pending(uid, user, data):
    expired = _expire_review_locks()
    rows = execute("SELECT user,state,created_at,locked_by FROM applications WHERE state='sended' ORDER BY created_at,id", all=True) or []
    return {'items': [dict(_card_row(r), locked_by=(_name(r['locked_by']) if r['locked_by'] and r['locked_by'] != uid else None)) for r in rows], 'expired_count': len(expired)}


async def a_search(uid, user, data):
    expired = _expire_review_locks()
    q = str(data.get('q') or '').strip()[:64]
    if not q:
        rows = execute('SELECT user,state,created_at,locked_by FROM applications ORDER BY created_at DESC,id DESC LIMIT 20', all=True)
    elif q.isdigit():
        rows = execute('SELECT user,state,created_at,locked_by FROM applications WHERE user=? OR id=? ORDER BY id DESC', (int(q), int(q)), all=True)
    elif q.startswith('@'):
        rows = execute('SELECT user,state,created_at,locked_by FROM applications WHERE tag=? ORDER BY id DESC', (q[1:],), all=True)
    else:
        safe = q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        rows = execute("SELECT user,state,created_at,locked_by FROM applications WHERE tag LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT 50", ('%' + safe + '%',), all=True)
    return {'items': [_card_row(r) for r in rows or []], 'expired_count': len(expired)}


def _expire_review_locks():
    try: minutes=max(1,min(240,int(S.get('review.lock_minutes'))))
    except Exception: minutes=15
    cutoff=(datetime.now(timezone.utc).timestamp()-minutes*60)
    rows=execute("SELECT user,locked_by,locked_at FROM applications WHERE state='sended' AND locked_by IS NOT NULL AND locked_at IS NOT NULL",all=True) or []
    expired=[]
    for r in rows:
        try:
            stamp=datetime.fromisoformat(str(r['locked_at']).replace('Z','+00:00')).timestamp()
            if stamp < cutoff: expired.append(int(r['user']))
        except Exception: expired.append(int(r['user']))
    for target in expired:
        execute("UPDATE applications SET locked_by=NULL,locked_at=NULL WHERE user=? AND state='sended'",(target,))
    return expired


async def a_card(uid, user, data):
    target = _uid_arg(data)
    expired = _expire_review_locks()
    r = _app(target)
    if not r:
        raise ApiError('Заявка не найдена', 'not_found', 404)
    try:
        answers = json.loads(r['answers'] or '{}')
    except (TypeError, ValueError):
        answers = {}
    reviewer, at = H.reviewer_for_application(r)
    lock = r['locked_by']
    if r['state'] == 'sended':
        ok, owner = H.lock_app(target, uid)
        if not ok:
            raise ApiError(f'Заявку сейчас рассматривает {_name(owner)}. Она автоматически освободится по тайм-ауту.', 'locked', 409)
        r = _app(target)
        lock = r['locked_by']
    blacklisted = bool(execute('SELECT 1 FROM blacklist WHERE user_id=?', (target,), one=True))
    try: lock_minutes=max(1,min(240,int(S.get('review.lock_minutes'))))
    except Exception: lock_minutes=15
    lock_expires_at=None
    if r['state']=='sended' and r['locked_at']:
        try: lock_expires_at=(datetime.fromisoformat(str(r['locked_at']).replace('Z','+00:00')).timestamp()+lock_minutes*60)*1000
        except Exception: pass
    return {'uid': target, 'name': _name(target), 'username': r['tag'], 'state': r['state'], 'comment': r['comment'], 'blacklisted': blacklisted,
            'reviewer': _name(reviewer) if reviewer else None, 'reviewed_at': at, 'created_at': r['created_at'],
            'locked_by': _name(lock) if lock and lock != uid else None, 'lock_expired': target in expired, 'lock_expires_at': lock_expires_at,
            'answers': [{'q': q['question_text'], 'a': str(answers.get(q['question_key'], 'Не заполнено'))} for q in _questions()]}


async def a_lock(uid, user, data):
    ok, owner = H.lock_app(_uid_arg(data), uid)
    if not ok:
        raise ApiError(f'Заявка занята администратором {_name(owner)}' if owner else 'Заявка не найдена', 'locked', 409)
    return {'ok': True}


async def a_approve(uid, user, data):
    target = _uid_arg(data)
    if execute('SELECT 1 FROM blacklist WHERE user_id=?', (target,), one=True):
        raise ApiError('Пользователь находится в чёрном списке. Сначала снимите ограничение.', 'forbidden', 403)
    try:
        ok, msg = await H.approve_application(target, uid)
    except PermissionError:
        raise ApiError('Недостаточно прав', 'forbidden', 403)
    if not ok:
        raise ApiError(msg or 'Не удалось одобрить заявку', 'conflict', 409)
    return {'ok': True, 'rcon': msg}


async def a_decline(uid, user, data):
    target = _uid_arg(data)
    final = bool(data.get('final'))
    if data.get('template_id') is not None:
        t = execute('SELECT template_text FROM decline_templates WHERE id=?', (int(data['template_id']),), one=True)
        if not t:
            raise ApiError('Шаблон не найден', 'not_found', 404)
        reason = t['template_text']
    else:
        reason = _s(data, 'reason', 1000)
    r = _app(target)
    if not r or r['state'] != 'sended':
        raise ApiError('Заявка уже обработана или не найдена.', 'conflict', 409)
    if r['locked_by'] not in (None, uid):
        raise ApiError('Заявку удерживает другой администратор.', 'locked', 409)
    history_status = 'canceled_final' if final else 'canceled'
    current_state = 'canceled_final' if final else 'created'
    with transaction(immediate=True) as c:
        cur = c.execute("UPDATE applications SET state=?,comment=?,answers=CASE WHEN ?='created' THEN '{}' ELSE answers END,reviewed_by=?,reviewed_at=?,locked_by=NULL,locked_at=NULL WHERE user=? AND state='sended' AND (locked_by IS NULL OR locked_by=?)",
                        (current_state, reason, current_state, uid, datetime.now(timezone.utc).isoformat(), target, uid))
        if cur.rowcount != 1:
            raise ApiError('Заявка уже была обработана.', 'conflict', 409)
    H.save_history(target, r['tag'], history_status, reason, r['answers'], uid)
    H.log_admin_action(uid, 'окончательно отклонил заявку' if final else 'отклонил заявку и автоматически открыл повторную подачу', target, reason)
    await H.refresh_admin_pending_notice()
    message = ('Окончательный отказ: ' if final else 'Заявка отклонена, но повторная подача уже доступна. Предыдущие ответы сброшены. Причина: ') + reason
    await H.notify_user(target, message)
    if not final:
        await H.send_fresh_menu(target)
    return {'ok': True, 'retry_available': not final}


async def a_retry(uid, user, data):
    target = _uid_arg(data)
    if execute('SELECT 1 FROM blacklist WHERE user_id=?', (target,), one=True):
        raise ApiError('Сначала удалите пользователя из чёрного списка.', 'forbidden', 403)
    r = _app(target)
    if not r or r['state'] != 'canceled':
        raise ApiError('Повторная попытка недоступна.', 'conflict', 409)
    H.save_history(target, r['tag'], 'canceled', r['comment'], r['answers'], uid)
    execute("UPDATE applications SET state='created',comment=NULL,answers='{}',locked_by=NULL,locked_at=NULL WHERE user=? AND state='canceled'", (target,))
    H.log_admin_action(uid, 'разрешил повторную подачу заявки', target)
    await H.notify_user(target, 'Администрация разрешила подать заявку повторно.')
    await H.send_fresh_menu(target)
    return {'ok': True}


async def a_resend(uid, user, data):
    target = _uid_arg(data)
    r = _app(target)
    if not r or r['state'] != 'applied':
        raise ApiError('Заявка не одобрена.', 'conflict', 409)
    link = await H.user_invite_link(target, regenerate=True)
    if not link:
        raise ApiError('Не удалось создать ссылку. Проверьте настройки приглашений.', 'unavailable', 503)
    H.log_admin_action(uid, 'повторно отправил ссылку', target)
    await H.notify_user(target, f'Ваша ссылка для вступления: {link}')
    return {'ok': True}


# ------------------------------------------------------------------ main-admin endpoints
async def m_settings(uid, user, data):
    inv = H.invite_settings()
    rc = execute('SELECT is_enabled FROM rcon_settings ORDER BY id LIMIT 1', one=True)
    return {'applications_open': _applications_open(),
            'invite': {'chat_id': inv.get('chat_id'), 'enabled': inv['enabled'], 'auto': inv['auto']},
            'rcon_enabled': bool(rc['is_enabled']) if rc else False,
            'lock_minutes': int(S.get('review.lock_minutes')), 'rules_url': S.get('server.rules_url') or ''}


async def m_set(uid, user, data):
    key = data.get('key')
    if key == 'review_lock_minutes':
        try: minutes=int(data.get('value'))
        except (TypeError,ValueError): raise ApiError('Укажите число минут')
        if not 1 <= minutes <= 240: raise ApiError('Допустимо от 1 до 240 минут')
        S.put('review.lock_minutes', minutes, uid)
        H.log_admin_action(uid, 'изменил тайм-аут рассмотрения', None, f'{minutes} мин.')
        return await m_settings(uid,user,data)
    if key == 'rules_url':
        value=str(data.get('value') or '').strip()
        if value and not value.startswith(('https://','http://','tg://')): raise ApiError('Укажите корректную ссылку')
        S.put('server.rules_url', value, uid)
        H.log_admin_action(uid, 'изменил ссылку на правила')
        return await m_settings(uid,user,data)
    value = bool(data.get('value'))
    if key == 'applications_open':
        execute('UPDATE applications_settings SET is_open=?,updated_by=?', (int(value), uid))
        H.log_admin_action(uid, 'изменил приём заявок', None, 'открыл' if value else 'закрыл')
    elif key == 'invite_enabled':
        execute('UPDATE invite_settings SET is_enabled=?,updated_by=?', (int(value), uid))
        H.log_admin_action(uid, 'изменил настройку ссылок', None, 'включил' if value else 'выключил')
    elif key == 'invite_auto':
        execute('UPDATE invite_settings SET auto_approve=?,updated_by=?', (int(value), uid))
        H.log_admin_action(uid, 'изменил автоодобрение заявок на вступление', None, 'включил' if value else 'выключил')
    elif key == 'rcon_enabled':
        execute('UPDATE rcon_settings SET is_enabled=?,updated_by=?,updated_at=CURRENT_TIMESTAMP', (int(value), uid))
        H.log_admin_action(uid, 'изменил настройку RCON', None, 'включил' if value else 'выключил')
    else:
        raise ApiError('Неизвестная настройка')
    return await m_settings(uid, user, data)


async def m_feature_settings(uid, user, data):
    groups={}
    for key, spec in S.FIELDS.items():
        kind=spec.get('kind')
        if kind in ('files','mrpack','video'):
            continue
        tab=spec.get('tab','other')
        groups.setdefault(tab, {'title': S.TABS.get(tab,{}).get('title',tab), 'items':[]})
        groups[tab]['items'].append({'key':key,'label':spec.get('label',key),'kind':kind,'value':S.get(key),'choices':spec.get('choices') or {},'min':spec.get('min'),'max':spec.get('max')})
    return {'groups':list(groups.values())}


async def m_feature_save(uid, user, data):
    key=_s(data,'key',100)
    if key not in S.FIELDS: raise ApiError('Неизвестная настройка')
    spec=S.FIELDS[key]; kind=spec.get('kind'); value=data.get('value')
    if kind=='bool': value=bool(value)
    elif kind=='int':
        try: value=int(value)
        except (TypeError,ValueError): raise ApiError('Укажите целое число')
        if value<int(spec.get('min',-1000000)) or value>int(spec.get('max',1000000)): raise ApiError('Значение вне допустимого диапазона')
    elif kind=='lines':
        value=value if isinstance(value,list) else str(value or '').splitlines()
        value=[str(x).strip() for x in value if str(x).strip()][:100]
    elif kind=='choice':
        if value not in (spec.get('choices') or {}): raise ApiError('Недопустимый вариант')
    else:
        value=str(value or '').strip()
        if len(value)>3500: raise ApiError('Слишком длинное значение')
        if kind=='url' and value:
            ok, normalized, error=S.validate_url(value)
            if not ok: raise ApiError(error)
            value=normalized
    S.put(key,value,uid); H.log_admin_action(uid,'изменил настройку',None,key)
    return await m_feature_settings(uid,user,data)


async def m_questions(uid, user, data):
    return {'items': [{'key': q['question_key'], 'text': q['question_text'], 'display': q['display_text'],
                       'type': (q['question_type'] or 'text').strip().lower(), 'choices': _choices(q['choices'])} for q in _questions()]}


async def m_q_save(uid, user, data):
    key = _s(data, 'key', 40)
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,39}', key):
        raise ApiError('Ключ: латиница, цифры и _, начинается с буквы')
    typ = _s(data, 'type', 10)
    if typ not in ('text', 'number', 'nick', 'choice'):
        raise ApiError('Неизвестный тип вопроса')
    text, display = _s(data, 'text', 500), _s(data, 'display', 500)
    text, display = H.safe_rich_html(text), H.safe_rich_html(display)
    choices = None
    if typ == 'choice':
        raw = data.get('choices') or []
        choices = normalize_choices(raw)
        if len(choices) < 2 or len(choices) > 50 or any(len(x) > 64 for x in choices):
            raise ApiError('Нужно от 2 до 50 вариантов, до 64 символов каждый')
        choices = json.dumps(choices, ensure_ascii=False)
    if execute('SELECT 1 FROM questions WHERE question_key=?', (key,), one=True):
        execute('UPDATE questions SET question_text=?,display_text=?,question_type=?,choices=? WHERE question_key=?', (text, display, typ, choices, key))
        H.log_admin_action(uid, 'изменил вопрос', None, key)
    else:
        execute('INSERT INTO questions(question_key,question_text,display_text,order_num,question_type,choices) VALUES(?,?,?,COALESCE((SELECT MAX(order_num)+1 FROM questions),1),?,?)', (key, text, display, typ, choices))
        H.log_admin_action(uid, 'добавил вопрос', None, key)
    return await m_questions(uid, user, data)


async def m_q_delete(uid, user, data):
    key = _s(data, 'key', 40)
    execute('DELETE FROM questions WHERE question_key=?', (key,))
    H.log_admin_action(uid, 'удалил вопрос', None, key)
    return await m_questions(uid, user, data)


async def m_texts(uid, user, data):
    rows = execute('SELECT text_key,description,text_content FROM texts ORDER BY text_key', all=True) or []
    return {'items': [{'key': r['text_key'], 'title': r['description'] or r['text_key'], 'text': r['text_content']} for r in rows]}


async def m_text_save(uid, user, data):
    key, text = _s(data, 'key', 80), _s(data, 'text')
    text = H.safe_rich_html(text)
    if not execute('UPDATE texts SET text_content=? WHERE text_key=?', (text, key)):
        raise ApiError('Текст не найден', 'not_found', 404)
    H.log_admin_action(uid, 'изменил текст бота', None, key)
    return await m_texts(uid, user, data)


async def m_admins(uid, user, data):
    rows = execute('SELECT user_id FROM admins ORDER BY user_id', all=True) or []
    return {'items': [{'id': r['user_id'], 'name': _name(r['user_id']), 'main': auth.is_main_admin(int(r['user_id']))} for r in rows]}


async def m_admin_add(uid, user, data):
    target = _uid_arg(data, 'id')
    if not auth.add_admin(target):
        raise ApiError('Администратор уже существует или не добавлен.', 'conflict', 409)
    H.log_admin_action(uid, 'добавил администратора', target)
    return await m_admins(uid, user, data)


async def m_admin_remove(uid, user, data):
    target = _uid_arg(data, 'id')
    if not auth.remove_admin(target):
        raise ApiError('Администратор не найден или является главным.', 'conflict', 409)
    H.log_admin_action(uid, 'удалил администратора', target)
    return await m_admins(uid, user, data)


async def m_blacklist(uid, user, data):
    rows = execute('SELECT user_id,reason,added_at FROM blacklist ORDER BY added_at DESC', all=True) or []
    return {'items': [{'id': r['user_id'], 'name': _name(r['user_id']), 'reason': r['reason'], 'added_at': r['added_at']} for r in rows]}


async def m_bl_add(uid, user, data):
    raw = _s(data, 'user', 64)
    reason = _s(data, 'reason', 500)
    if raw.startswith('@'):
        found = execute('SELECT user,tag FROM applications WHERE tag=?', (raw[1:],), one=True)
        if not found:
            raise ApiError('Пользователь с таким username не найден в заявках. Используйте числовой ID.')
        target, tag = found['user'], found['tag']
    elif raw.isdigit():
        target = int(raw); f = execute('SELECT tag FROM applications WHERE user=?', (target,), one=True); tag = f['tag'] if f else None
    else:
        raise ApiError('Укажите числовой ID или @username')
    if execute('SELECT 1 FROM blacklist WHERE user_id=?', (target,), one=True):
        raise ApiError('Пользователь уже в чёрном списке.', 'conflict', 409)
    execute('INSERT INTO blacklist(user_id,tag,reason,added_by) VALUES(?,?,?,?)', (target, tag, reason, uid))
    execute("UPDATE applications SET state='canceled',comment=? WHERE user=? AND state='sended'", ('Чёрный список: ' + reason, target))
    H.log_admin_action(uid, 'добавил в чёрный список', target, reason)
    await H.refresh_admin_pending_notice()
    return await m_blacklist(uid, user, data)


async def m_bl_remove(uid, user, data):
    target = _uid_arg(data, 'id')
    execute('DELETE FROM blacklist WHERE user_id=?', (target,))
    H.log_admin_action(uid, 'удалил из чёрного списка', target)
    return await m_blacklist(uid, user, data)


async def m_templates(uid, user, data):
    rows = execute('SELECT id,template_text FROM decline_templates ORDER BY id DESC', all=True) or []
    return {'items': [{'id': r['id'], 'text': r['template_text']} for r in rows]}


async def m_tpl_add(uid, user, data):
    text = _s(data, 'text', 1000)
    execute('INSERT INTO decline_templates(template_text,added_by) VALUES(?,?)', (text, uid))
    H.log_admin_action(uid, 'добавил шаблон отказа', None, text)
    return await m_templates(uid, user, data)


async def m_tpl_delete(uid, user, data):
    tid = _uid_arg(data, 'id')
    execute('DELETE FROM decline_templates WHERE id=?', (tid,))
    H.log_admin_action(uid, 'удалил шаблон отказа', None, f'#{tid}')
    return await m_templates(uid, user, data)


async def m_log(uid, user, data):
    try:
        page = max(0, int(data.get('page', 0)))
    except (TypeError, ValueError):
        page = 0
    size = 20
    total = execute('SELECT COUNT(*) n FROM admin_action_log', one=True)['n']
    rows = execute('SELECT admin_id,action,target_id,details,created_at FROM admin_action_log ORDER BY id DESC LIMIT ? OFFSET ?', (size, page * size), all=True) or []
    return {'total': total, 'page': page, 'size': size,
            'items': [{'admin': _name(r['admin_id']), 'action': r['action'], 'target': _name(r['target_id']) if r['target_id'] else None,
                       'details': r['details'], 'at': r['created_at']} for r in rows]}


# ------------------------------------------------------------------ dispatch
ROUTES = {
    # level: user (any), admin, main
    'me': (me, 'user'), 'server': (server, 'user'), 'server_video': (server_video, 'user'),
    'application': (application, 'user'), 'submit': (submit, 'user'), 'invite': (invite, 'user'),
    'build': (build, 'user'), 'build_send': (build_send, 'user'),
    'a_pending': (a_pending, 'admin'), 'a_search': (a_search, 'admin'), 'a_card': (a_card, 'admin'),
    'a_lock': (a_lock, 'admin'), 'a_approve': (a_approve, 'admin'), 'a_decline': (a_decline, 'admin'),
    'a_retry': (a_retry, 'admin'), 'a_resend': (a_resend, 'admin'),
    'm_settings': (m_settings, 'main'), 'm_set': (m_set, 'main'),
    'm_feature_settings': (m_feature_settings, 'main'), 'm_feature_save': (m_feature_save, 'main'),
    'm_questions': (m_questions, 'main'), 'm_q_save': (m_q_save, 'main'), 'm_q_delete': (m_q_delete, 'main'),
    'm_texts': (m_texts, 'main'), 'm_text_save': (m_text_save, 'main'),
    'm_admins': (m_admins, 'main'), 'm_admin_add': (m_admin_add, 'main'), 'm_admin_remove': (m_admin_remove, 'main'),
    'm_blacklist': (m_blacklist, 'main'), 'm_bl_add': (m_bl_add, 'main'), 'm_bl_remove': (m_bl_remove, 'main'),
    'm_templates': (m_templates, 'main'), 'm_tpl_add': (m_tpl_add, 'main'), 'm_tpl_delete': (m_tpl_delete, 'main'),
    'm_log': (m_log, 'main'),
}


async def dispatch(action: str, user: dict, data: dict) -> dict:
    """Run one API action for an already authenticated Telegram user."""
    if not S.get('miniapp.enabled'):
        raise ApiError('Мини-приложение отключено администрацией.', 'disabled', 403)
    route = ROUTES.get(action)
    if route is None:
        raise ApiError('Неизвестный метод', 'not_found', 404)
    uid = int(user['id'])
    if not rate_ok(uid):
        raise ApiError('Слишком много запросов. Подождите немного.', 'rate_limited', 429)
    fn, level = route
    if level == 'main' and not auth.is_main_admin(uid):
        raise ApiError('Недостаточно прав', 'forbidden', 403)
    if level == 'admin' and not auth.is_admin(uid):
        raise ApiError('Недостаточно прав', 'forbidden', 403)
    H.touch_user(user)
    return await fn(uid, user, data if isinstance(data, dict) else {})


# ------------------------------------------------------------------ HTTP layer (aiohttp)
def create_app(bot_token: str):
    from aiohttp import web

    @web.middleware
    async def headers(request, handler):
        resp = await handler(request)
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        resp.headers['Referrer-Policy'] = 'no-referrer'
        resp.headers['Content-Security-Policy'] = ("default-src 'self'; script-src 'self' https://telegram.org; "
                                                   "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; base-uri 'none'")
        resp.headers['Cache-Control'] = 'no-store'
        return resp

    async def api(request):
        action = request.match_info['action']
        user = verify_init_data(request.headers.get('X-Init-Data', ''), bot_token)
        if user is None:
            return web.json_response({'error': 'Откройте приложение из Telegram.', 'code': 'unauthorized'}, status=401)
        try:
            data = await request.json() if request.can_read_body else {}
        except ValueError:
            data = {}
        try:
            return web.json_response(await dispatch(action, user, data))
        except ApiError as e:
            return web.json_response({'error': e.message, 'code': e.code}, status=e.status)
        except Exception:
            log.exception('api %s failed', action)
            return web.json_response({'error': 'Внутренняя ошибка. Попробуйте позже.', 'code': 'internal'}, status=500)

    async def index(request):
        return web.FileResponse(STATIC_DIR / 'index.html')

    async def health(request):
        return web.json_response({'ok': True, 'enabled': bool(S.get('miniapp.enabled'))})

    app = web.Application(middlewares=[headers], client_max_size=64 * 1024)
    app.router.add_post('/api/{action}', api)
    app.router.add_get('/healthz', health)
    app.router.add_get('/', index)
    app.router.add_static('/static/', STATIC_DIR, follow_symlinks=False)
    return app


async def start_server(bot_token: str, host: str, port: int):
    from aiohttp import web
    runner = web.AppRunner(create_app(bot_token))
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info('Mini App server listening on %s:%s', host, port)
    return runner
