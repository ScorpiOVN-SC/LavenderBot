"""Admin-editable settings, validators and pure helpers (no aiogram imports).

Every setting lives in the ``bot_settings`` table as JSON and has a default, so
a fresh database works in "safe mode": anything left empty is simply not shown.
"""
from __future__ import annotations
import hashlib, json, os
from urllib.parse import urlparse
from db import execute

# ---------------------------------------------------------------- registry
# kind: text | url | lines | chat_id | int | bool | choice | video | mrpack | files
FIELDS: dict[str, dict] = {
    # --- Сборка ---------------------------------------------------------
    'build.q_text':       dict(tab='build', kind='text', label='Текст первого экрана (вопрос)', default='У тебя официальный Minecraft или лицензионка?'),
    'build.btn_license':  dict(tab='build', kind='text', label='Кнопка «Лицензия»', default='Лицензия'),
    'build.btn_pirate':   dict(tab='build', kind='text', label='Кнопка «Пиратка»', default='Пиратка'),
    'build.btn_back':     dict(tab='build', kind='text', label='Кнопка «Назад»', default='← Назад'),
    'build.btn_help':     dict(tab='build', kind='text', label='Кнопка «Помощь»', default='Помощь'),
    'build.help_url':     dict(tab='build', kind='url',  label='Ссылка кнопки «Помощь»', default=''),
    'build.pirate_text':  dict(tab='build', kind='text', label='Пиратка: текст сообщения', default='Сборка для пиратской версии Minecraft.'),
    'build.pirate_btn':   dict(tab='build', kind='text', label='Пиратка: подпись кнопки-ссылки', default='Скачать сборку'),
    'build.pirate_url':   dict(tab='build', kind='url',  label='Пиратка: URL кнопки-ссылки', default=''),
    'build.pirate_files': dict(tab='build', kind='files', label='Пиратка: доп. вложения', default=[]),
    'build.license_file': dict(tab='build', kind='mrpack', label='Лицензия: файл сборки (.mrpack)', default=None),
    'build.license_text': dict(tab='build', kind='text', label='Лицензия: текст сообщения', default='Сборка для лицензионной версии Minecraft (файл .mrpack).'),
    'build.license_files': dict(tab='build', kind='files', label='Лицензия: доп. вложения', default=[]),
    # --- Мини-приложение -----------------------------------------------------
    'miniapp.enabled': dict(tab='miniapp', kind='bool', label='Мини-приложение включено', default=False),
    'miniapp.url':     dict(tab='miniapp', kind='url', label='Публичный HTTPS-адрес (если не задан WEBAPP_URL)', default=''),
    'review.lock_minutes': dict(tab='review', kind='int', label='Автоматически снимать блокировку заявки через минут', default=15, min=1, max=240),
    'server.rules_url': dict(tab='server', kind='url', label='Ссылка на правила сервера', default=''),
    # --- Видео «О сервере» -------------------------------------------------
    'video.file':   dict(tab='video', kind='video', label='Видео', default=None),
    'video.url':    dict(tab='video', kind='url', label='Прямая HTTPS-ссылка на видео для встроенного проигрывателя', default=''),
    # --- Триггеры в группе -----------------------------------------------
    'trg.enabled':      dict(tab='trg', kind='bool', label='Триггерные ответы', default=False),
    'trg.group_id':     dict(tab='trg', kind='chat_id', label='ID группы (target_group_id)', default=None),
    'trg.triggers':     dict(tab='trg', kind='lines', label='Триггеры (по одному в строке)', default=[]),
    'trg.reply':        dict(tab='trg', kind='text', label='Текст ответа', default=''),
    'trg.mode':         dict(tab='trg', kind='choice', label='Сопоставление', default='contains',
                             choices={'contains': 'вхождение в сообщение', 'exact': 'точное совпадение'}),
    'trg.button':       dict(tab='trg', kind='bool', label='Кнопка «Открыть чат с ботом»', default=False),
    'trg.button_label': dict(tab='trg', kind='text', label='Подпись кнопки чата', default='Открыть чат с ботом'),
    'trg.cooldown':     dict(tab='trg', kind='int', label='Пауза между ответами в группе, сек', default=5, min=0, max=3600),
    # --- Пометка «отмечено» --------------------------------------------------
    'mark.enabled': dict(tab='mark', kind='bool', label='Пометка при реакции админа', default=True),
    'mark.text':    dict(tab='mark', kind='text', label='Текст пометки', default='✅ отмечено'),
    'mark.unmark':  dict(tab='mark', kind='bool', label='Снимать пометку при снятии реакции', default=False),
}

TABS: dict[str, dict] = {
    'miniapp': dict(title='Мини-приложение', preview=None,
                    hint='Когда включено, пользователи работают с ботом только через мини-приложение (бот показывает одну кнопку «Открыть»). Админ-панель в боте остаётся. Нужен публичный HTTPS-адрес.'),
    'build': dict(title='Сборка', preview='build:open',
                  hint='Раздел «Сборка» в главном меню. Незаполненные ссылка и вложения скрываются.'),
    'review': dict(title='Рассмотрение заявок', preview=None, hint='Заявка автоматически закрепляется за администратором при открытии и освобождается по тайм-ауту.'),
    'server': dict(title='Сервер', preview='menu:server', hint='Ссылка на правила отображается в разделе «О сервере».'),
    'video': dict(title='Видео «О сервере»', preview='menu:server',
                  hint='Видео хранится как file_id, показывается только на экране «О сервере» и удаляется при выходе из него (при следующем открытии отправляется заново по file_id).'),
    'trg':   dict(title='Триггеры в группе',  preview=None,
                  hint='Бот отвечает только в указанной группе. В группе у бота должны быть права читать сообщения (отключите Privacy Mode или сделайте бота админом).'),
    'mark':  dict(title='Пометка «отмечено»', preview=None,
                  hint='Когда админ ставит реакцию на сообщение бота с ником в теме, к сообщению добавляется пометка.'),
}

MAX_ATTACHMENTS = 10
MAX_TEXT = 3500


# ---------------------------------------------------------------- storage
def default(key: str):
    value = FIELDS[key]['default']
    return list(value) if isinstance(value, list) else value


def get(key: str):
    row = execute('SELECT value FROM bot_settings WHERE key=?', (key,), one=True)
    if row is not None:
        try:
            return json.loads(row['value'])
        except (TypeError, ValueError):
            pass
    return default(key)


def is_set(key: str) -> bool:
    return execute('SELECT 1 FROM bot_settings WHERE key=?', (key,), one=True) is not None


def put(key: str, value, admin_id: int | None = None) -> None:
    if key not in FIELDS:
        raise KeyError(key)
    execute('INSERT INTO bot_settings(key,value,updated_by,updated_at) VALUES(?,?,?,CURRENT_TIMESTAMP) '
            'ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_by=excluded.updated_by,updated_at=CURRENT_TIMESTAMP',
            (key, json.dumps(value, ensure_ascii=False), admin_id))


def reset(key: str) -> None:
    execute('DELETE FROM bot_settings WHERE key=?', (key,))


def text_or(key: str, fallback: str = '⁣') -> str:
    """Never return an empty string for a message body (Telegram rejects it)."""
    value = get(key)
    return value if isinstance(value, str) and value.strip() else (default(key) or fallback)


def files(key: str) -> list[dict]:
    value = get(key)
    return [x for x in value if isinstance(x, dict) and x.get('file_id')] if isinstance(value, list) else []


def one_file(key: str) -> dict | None:
    value = get(key)
    return value if isinstance(value, dict) and value.get('file_id') else None


def get_video() -> dict | None:
    """Configured video; SERVER_VIDEO_FILE_ID in the environment is the config fallback."""
    video = one_file('video.file')
    if video:
        return video
    env_id = os.getenv('SERVER_VIDEO_FILE_ID', '').strip()
    return {'type': 'video', 'file_id': env_id} if env_id else None


def miniapp_url() -> str:
    """Public https URL of the mini app: admin setting first, WEBAPP_URL from the environment second."""
    url = (get('miniapp.url') or os.getenv('WEBAPP_URL', '') or '').strip()
    ok, url, _ = validate_url(url)
    return url if ok and url.startswith('https://') else ''


def miniapp_active() -> bool:
    return bool(get('miniapp.enabled')) and bool(miniapp_url())


def video_for(screen: str) -> dict | None:
    """The video is shown on the «О сервере» screen only."""
    return get_video() if screen == 'server' else None


# ---------------------------------------------------------------- validation
def validate_url(value: str) -> tuple[bool, str, str]:
    v = (value or '').strip()
    if not v or len(v) > 2000 or any(ch.isspace() for ch in v):
        return False, '', 'Укажите ссылку без пробелов (до 2000 символов).'
    try:
        parsed = urlparse(v)
    except ValueError:
        return False, '', 'Некорректная ссылка.'
    if parsed.scheme not in ('http', 'https', 'tg') or not parsed.netloc:
        return False, '', 'Ссылка должна начинаться с http://, https:// или tg:// и содержать адрес.'
    if parsed.scheme in ('http', 'https') and ('.' not in parsed.netloc and parsed.netloc.split(':')[0] != 'localhost'):
        return False, '', 'Некорректный адрес в ссылке.'
    return True, v, ''


def validate_mrpack_name(name: str | None) -> bool:
    n = (name or '').strip().lower()
    return len(n) > len('.mrpack') and n.endswith('.mrpack')


def parse_lines(text: str, limit: int = 50, max_len: int = 200) -> tuple[bool, list[str], str]:
    seen, out = set(), []
    for raw in (text or '').splitlines():
        item = ' '.join(raw.split())
        if not item or item.casefold() in seen:
            continue
        if len(item) > max_len:
            return False, [], f'Каждый триггер — не длиннее {max_len} символов.'
        seen.add(item.casefold()); out.append(item)
    if not out:
        return False, [], 'Укажите хотя бы один триггер (каждый с новой строки).'
    if len(out) > limit:
        return False, [], f'Не больше {limit} триггеров.'
    return True, out, ''


def validate_text(value: str) -> tuple[bool, str, str]:
    v = (value or '').strip()
    if not v:
        return False, '', 'Значение не должно быть пустым.'
    if len(v) > MAX_TEXT:
        return False, '', f'Слишком длинное значение. Максимум {MAX_TEXT} символов.'
    return True, v, ''


def validate_int(value: str, lo: int, hi: int) -> tuple[bool, int, str]:
    try:
        n = int((value or '').strip())
    except ValueError:
        return False, 0, 'Введите целое число.'
    if not lo <= n <= hi:
        return False, 0, f'Допустимо от {lo} до {hi}.'
    return True, n, ''


def validate_chat_id(value: str) -> tuple[bool, int, str]:
    try:
        n = int((value or '').strip())
    except ValueError:
        return False, 0, 'Введите числовой ID группы (например -1001234567890).'
    if n == 0 or abs(n) < 10000:
        return False, 0, 'Укажите корректный числовой ID чата.'
    return True, n, ''


# ---------------------------------------------------------------- triggers
_STRIP = ' \t\r\n.,!?…;:-—"\'()«»'


def normalize(value: str) -> str:
    return ' '.join((value or '').casefold().replace('ё', 'е').split())


def match_trigger(text: str, triggers: list[str], mode: str = 'contains') -> str | None:
    """Case-insensitive match. 'contains' (default): trigger occurs in the message;
    'exact': the whole message equals the trigger (surrounding punctuation ignored)."""
    body = normalize(text)
    if not body:
        return None
    for trigger in triggers or []:
        needle = normalize(trigger)
        if not needle:
            continue
        if mode == 'exact':
            if body.strip(_STRIP) == needle.strip(_STRIP):
                return trigger
        elif needle in body:
            return trigger
    return None


class ReplyGuard:
    """Anti-spam: at most one reply per message and a minimum pause per chat."""
    def __init__(self, memory: int = 500):
        self._seen: dict[tuple[int, int], None] = {}
        self._last: dict[int, float] = {}
        self._memory = memory

    def allow(self, chat_id: int, message_id: int, now: float, cooldown: float) -> bool:
        key = (chat_id, message_id)
        if key in self._seen:
            return False
        if cooldown > 0 and now - self._last.get(chat_id, -1e18) < cooldown:
            return False
        self._seen[key] = None
        if len(self._seen) > self._memory:
            self._seen.pop(next(iter(self._seen)))
        self._last[chat_id] = now
        return True


# ---------------------------------------------------------------- media records
def signature(items: list[dict]) -> str:
    raw = json.dumps([[i.get('type'), i.get('file_id')] for i in items], ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()


def media_record(uid: int, media_key: str) -> tuple[str, list[int]] | None:
    row = execute('SELECT signature,message_ids FROM media_messages WHERE user_id=? AND media_key=?', (uid, media_key), one=True)
    if not row:
        return None
    try:
        return row['signature'], [int(x) for x in json.loads(row['message_ids'])]
    except (TypeError, ValueError):
        return None


def save_media_record(uid: int, media_key: str, sig: str, ids: list[int]) -> None:
    execute('INSERT INTO media_messages(user_id,media_key,signature,message_ids,updated_at) VALUES(?,?,?,?,CURRENT_TIMESTAMP) '
            'ON CONFLICT(user_id,media_key) DO UPDATE SET signature=excluded.signature,message_ids=excluded.message_ids,updated_at=CURRENT_TIMESTAMP',
            (uid, media_key, sig, json.dumps(ids)))


def forget_media(uid: int, media_key: str | None = None) -> list[int]:
    """Drop records (all of the user's or one key); returns the message ids that were tracked."""
    if media_key is None:
        rows = execute('SELECT message_ids FROM media_messages WHERE user_id=?', (uid,), all=True) or []
        execute('DELETE FROM media_messages WHERE user_id=?', (uid,))
    else:
        rows = execute('SELECT message_ids FROM media_messages WHERE user_id=? AND media_key=?', (uid, media_key), all=True) or []
        execute('DELETE FROM media_messages WHERE user_id=? AND media_key=?', (uid, media_key))
    ids: list[int] = []
    for r in rows:
        try:
            ids += [int(x) for x in json.loads(r['message_ids'])]
        except (TypeError, ValueError):
            pass
    return ids


# ---------------------------------------------------------------- nick notices / marks
def track_nick_notice(chat_id: int, message_id: int, topic_id: int | None, user_id: int, base_html: str) -> None:
    execute('INSERT OR REPLACE INTO nick_notices(chat_id,message_id,topic_id,user_id,base_html,marked) VALUES(?,?,?,?,?,0)',
            (chat_id, message_id, topic_id, user_id, base_html))


def nick_notice(chat_id: int, message_id: int):
    return execute('SELECT * FROM nick_notices WHERE chat_id=? AND message_id=?', (chat_id, message_id), one=True)


def claim_mark(chat_id: int, message_id: int, admin_id: int) -> bool:
    """Atomically flip marked 0->1. Only the caller that wins the race edits the message."""
    return execute('UPDATE nick_notices SET marked=1,marked_by=?,marked_at=CURRENT_TIMESTAMP WHERE chat_id=? AND message_id=? AND marked=0',
                   (admin_id, chat_id, message_id)) == 1


def claim_unmark(chat_id: int, message_id: int, admin_id: int) -> bool:
    return execute('UPDATE nick_notices SET marked=0,marked_by=NULL,marked_at=NULL WHERE chat_id=? AND message_id=? AND marked=1 AND marked_by=?',
                   (chat_id, message_id, admin_id)) == 1


def revert_mark(chat_id: int, message_id: int, was_marked: bool, admin_id: int | None) -> None:
    if was_marked:
        execute('UPDATE nick_notices SET marked=1,marked_by=? WHERE chat_id=? AND message_id=?', (admin_id, chat_id, message_id))
    else:
        execute('UPDATE nick_notices SET marked=0,marked_by=NULL,marked_at=NULL WHERE chat_id=? AND message_id=?', (chat_id, message_id))
