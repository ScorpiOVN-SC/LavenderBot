"""Telegram-facing features: server video, «Сборка», group triggers, reaction marks
and the admin-panel tabs that configure them. Business rules live in settings_store.
"""
from __future__ import annotations
import html, logging, time
from types import SimpleNamespace
from aiogram import Bot
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, MessageReactionUpdated
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
import auth, navigation
import settings_store as S
from db import execute

log = logging.getLogger('lavender.features')

D: SimpleNamespace | None = None  # helpers from main.py, injected with bind()


def bind(**helpers) -> None:
    """main.py passes safe_edit/esc/strip_emoji/set_input/... here (avoids a circular import)."""
    global D
    D = SimpleNamespace(**helpers)


# ---------------------------------------------------------------- keyboards
def mk(rows) -> InlineKeyboardMarkup:
    """rows of (text, callback_data) or (text, 'url', url); empty labels are skipped."""
    out = []
    for row in rows:
        line = []
        for b in row:
            label = D.strip_emoji(b[0]).strip()[:60]
            if not label:
                continue
            if len(b) == 3:
                line.append(InlineKeyboardButton(text=label, url=b[2]))
            else:
                line.append(InlineKeyboardButton(text=label, callback_data=b[1]))
        if line:
            out.append(line)
    return InlineKeyboardMarkup(inline_keyboard=out)


# ---------------------------------------------------------------- media delivery (by file_id only)
async def message_exists(bot: Bot, chat_id: int, message_id: int) -> bool:
    """Side-effect-free probe: editing markup to the same (empty) value answers
    'not modified' if the message is still there and 'not found' if it was deleted."""
    try:
        await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=None)
        return True
    except TelegramBadRequest as e:
        m = str(e).lower()
        return not ('not found' in m or 'message_id_invalid' in m or 'message to edit' in m)
    except Exception:
        return True  # unknown error: assume it exists rather than risk re-sending


async def detach_anchor(bot: Bot, chat: int, uid: int, state) -> None:
    """Delete the editable menu message so the text is re-sent *below* freshly sent media."""
    row = D.get_session(chat, uid)
    mid = row['anchor_message_id'] if row else None
    if not mid:
        return
    try:
        await bot.delete_message(chat_id=chat, message_id=mid)
    except Exception as e:
        log.warning('could not detach anchor %s/%s: %s', chat, mid, e)
        return
    execute('DELETE FROM ui_sessions WHERE chat_id=? AND user_id=?', (chat, uid))
    await state.update_data(last_rendered_text=None, last_rendered_kb=None, anchor_message_id=None)


async def _send_by_kind(bot: Bot, chat: int, kind: str, file_id: str, item: dict | None = None, silent: bool = False):
    item = item or {}
    common = {'disable_notification': True} if silent else {}
    if kind == 'video':
        extra = {k: item[k] for k in ('duration', 'width', 'height') if item.get(k)}
        return await bot.send_video(chat, video=file_id, supports_streaming=True, **extra, **common)
    if kind == 'animation':
        return await bot.send_animation(chat, animation=file_id, **common)
    if kind == 'audio':
        return await bot.send_audio(chat, audio=file_id, **common)
    if kind == 'photo':
        return await bot.send_photo(chat, photo=file_id, **common)
    return await bot.send_document(chat, document=file_id, **common)


# Media belongs to exactly one screen. When any other screen is shown, it is deleted.
SCREEN_MEDIA = {'server_info': ('video_server',), 'build_pirate': ('build_pirate',), 'build_license': ('build_license',)}


async def cleanup_media(bot: Bot, chat: int, uid: int, keep: tuple = ()) -> None:
    rows = execute('SELECT media_key FROM media_messages WHERE user_id=?', (uid,), all=True) or []
    for row in rows:
        key = row['media_key']
        if key in keep:
            continue
        for mid in S.forget_media(uid, key):
            try:
                await bot.delete_message(chat_id=chat, message_id=mid)
            except Exception as e:
                log.debug('media cleanup: %s/%s: %s', chat, mid, e)


async def cleanup_for_screen(bot: Bot, chat: int, uid: int, state) -> None:
    """Called before every render: keep only the media of the screen that is on top of the stack."""
    try:
        stack = (await state.get_data()).get('navigation_stack') or []
        top = stack[-1].get('screen') if stack else None
        await cleanup_media(bot, chat, uid, SCREEN_MEDIA.get(top, ()))
    except Exception:
        log.exception('media cleanup failed')


async def ensure_media(bot: Bot, chat: int, uid: int, state, media_key: str, items: list[dict]) -> bool:
    """Show ``items`` once. If they were already delivered and are still in the chat,
    nothing is sent. Sending always uses the cached file_id - no upload/download."""
    items = [i for i in items if i and i.get('file_id')]
    if not items:
        return False
    try:
        sig = S.signature(items)
        rec = S.media_record(uid, media_key)
        if rec and rec[0] == sig and rec[1] and await message_exists(bot, chat, rec[1][0]):
            return True
        await detach_anchor(bot, chat, uid, state)
        sent_ids = []
        for item in items:
            try:
                msg = await _send_by_kind(bot, chat, item.get('type', 'document'), item['file_id'], item)
                sent_ids.append(msg.message_id)
            except Exception:
                log.exception('media %s: could not send %s item', media_key, item.get('type'))
        if sent_ids:
            S.save_media_record(uid, media_key, sig, sent_ids)
        return bool(sent_ids)
    except Exception:
        log.exception('ensure_media failed for %s; screen continues without it', media_key)
        return False


# ---------------------------------------------------------------- user screens
def _label(key: str) -> str:
    v = S.get(key)
    return v if isinstance(v, str) and v.strip() else (S.default(key) or '')


def _help_row():
    url = S.get('build.help_url')
    ok, url, _ = S.validate_url(url or '')
    return [(_label('build.btn_help'), 'url', url)] if ok else None


def _back_row():
    return [(_label('build.btn_back') or '← Назад', 'nav:back')]


async def show_server(bot, chat, uid, state):
    """«О сервере»: optional video once per delivery; buttons only edit the text."""
    video = S.video_for('server')
    if video:
        await ensure_media(bot, chat, uid, state, 'video_server', [dict(video, type='video')])
    return await D.safe_edit(bot, chat, uid, D.esc(D.get_text('server_info_text')), mk([[('← Назад', 'nav:back')]]), state)


def _build_allowed(uid: int) -> bool:
    """«Сборка» is for users with an approved application (admins may preview)."""
    if auth.is_admin(uid):
        return True
    row = execute('SELECT state FROM applications WHERE user=?', (uid,), one=True)
    return bool(row and row['state'] == 'applied')


async def show_build(screen: str, bot, chat, uid, state):
    rows = []
    if not _build_allowed(uid):
        return await D.safe_edit(bot, chat, uid, 'Сборка доступна после одобрения заявки.', mk([[('← Назад', 'nav:back')]]), state)
    if screen == 'build':
        text = S.text_or('build.q_text')
        rows.append([(_label('build.btn_license'), 'build:license'), (_label('build.btn_pirate'), 'build:pirate')])
    elif screen == 'build_pirate':
        await ensure_media(bot, chat, uid, state, 'build_pirate', S.files('build.pirate_files'))
        text = S.text_or('build.pirate_text')
        ok, url, _ = S.validate_url(S.get('build.pirate_url') or '')
        if ok:
            rows.append([(_label('build.pirate_btn'), 'url', url)])
    else:  # build_license
        pack = S.one_file('build.license_file')
        items = ([dict(pack, type='document')] if pack else []) + S.files('build.license_files')
        await ensure_media(bot, chat, uid, state, 'build_license', items)
        text = S.text_or('build.license_text')
    help_row = _help_row()
    if help_row:
        rows.append(help_row)
    rows.append(_back_row())
    return await D.safe_edit(bot, chat, uid, D.esc(text), mk(rows), state)


async def build_callback(bot, chat, uid, state, p: list[str]):
    action = p[1] if len(p) > 1 else ''
    screen = {'open': 'build', 'pirate': 'build_pirate', 'license': 'build_license'}.get(action)
    if not screen:
        return
    await D.push_screen(state, screen, {})
    return await show_build(screen, bot, chat, uid, state)


# ---------------------------------------------------------------- admin panel
def _fmt_size(n) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ''
    return f'{n / 1024 / 1024:.1f} МБ' if n >= 1024 * 1024 else f'{max(1, n // 1024)} КБ'


def _item_summary(it: dict) -> str:
    bits = [it.get('name') or it.get('type') or 'файл']
    if it.get('type') == 'video' and it.get('duration'):
        bits.append(f"{it['duration']} с")
    if it.get('width') and it.get('height'):
        bits.append(f"{it['width']}×{it['height']}")
    if it.get('size'):
        bits.append(_fmt_size(it['size']))
    return ', '.join(str(b) for b in bits)


def value_summary(key: str) -> str:
    spec = S.FIELDS[key]; kind = spec['kind']; v = S.get(key)
    if kind == 'text':
        return D.esc(v if len(v) <= 70 else v[:67] + '...') if v else 'не задан'
    if kind == 'url':
        return D.esc(v) if v else 'не задана (кнопка скрыта)'
    if kind == 'lines':
        return f'{len(v)} шт.' if v else 'не заданы'
    if kind == 'chat_id':
        return f'<code>{v}</code>' if v is not None else 'не задан'
    if kind == 'int':
        return str(v)
    if kind == 'bool':
        return 'включено' if v else 'выключено'
    if kind == 'choice':
        return D.esc(spec['choices'].get(v, v))
    if kind in ('video', 'mrpack'):
        it = S.one_file(key)
        if it:
            return D.esc(_item_summary(it))
        if key == 'video.file' and S.get_video():
            return 'file_id из SERVER_VIDEO_FILE_ID'
        return 'не загружен'
    if kind == 'files':
        items = S.files(key)
        return (f'{len(items)} шт.: ' + D.esc('; '.join(i.get('name') or i.get('type', 'файл') for i in items))[:200]) if items else 'нет'
    return D.esc(str(v))


async def show_tab(bot, chat, uid, state, tab: str):
    if not auth.is_main_admin(uid):
        return await D.denied(bot, chat, uid, state)
    meta = S.TABS[tab]
    lines = [f'<b>{D.esc(meta["title"])}</b>', D.esc(meta['hint']), '']
    if tab == 'miniapp':
        state_line = 'активно' if S.miniapp_active() else ('выключено' if not S.get('miniapp.enabled') else 'включено, но не задан публичный HTTPS-адрес (WEBAPP_URL или поле ниже)')
        lines += [f'Статус: {state_line}', f'Адрес: {D.esc(S.miniapp_url() or "не задан")}', '']
    rows = []
    for key, spec in S.FIELDS.items():
        if spec['tab'] != tab:
            continue
        lines.append(f'• {D.esc(spec["label"])}: {value_summary(key)}')
        if spec['kind'] == 'bool':
            rows.append([(f'{spec["label"]}: {"Вкл" if S.get(key) else "Выкл"}', f'cfg:tog:{key}')])
        elif spec['kind'] == 'choice':
            rows.append([(f'{spec["label"]}: {spec["choices"].get(S.get(key), S.get(key))}', f'cfg:cyc:{key}')])
        else:
            rows.append([(spec['label'], f'cfg:f:{key}')])
    if meta.get('preview'):
        rows.append([('Открыть как пользователь', meta['preview'])])
    rows.append([('← Назад', 'nav:back')])
    return await D.safe_edit(bot, chat, uid, '\n'.join(lines), mk(rows), state)


_PROMPTS = {
    'text': 'Введите новый текст:',
    'url': 'Введите ссылку (http://, https:// или tg://):',
    'lines': 'Введите триггеры — по одному слову или фразе в строке. Регистр не важен:',
    'chat_id': 'Введите числовой ID группы (например -1001234567890). Бот должен состоять в группе:',
    'int': 'Введите целое число:',
    'video': 'Отправьте видео (именно как видео, а не как файл) или вставьте его file_id:',
    'mrpack': 'Отправьте файл сборки с расширением .mrpack или вставьте его file_id:',
    'files': 'Отправьте файл (документ, видео, фото, аудио) или вставьте file_id:',
}


async def show_field(bot, chat, uid, state, key: str):
    if not auth.is_main_admin(uid):
        return await D.denied(bot, chat, uid, state)
    spec = S.FIELDS[key]; kind = spec['kind']
    text = f'<b>{D.esc(spec["label"])}</b>\nСейчас: {value_summary(key)}'
    if kind == 'files':
        text += f'\n\nМаксимум {S.MAX_ATTACHMENTS} вложений. Выдаются по file_id, повторной загрузки нет.'
    if key == 'video.file':
        text += '\n\nФайл не скачивается ботом: сохраняется только file_id. Видео отправляется с supports_streaming; длительность, размеры и превью берутся из исходного файла.'
    rows = []
    if kind == 'files':
        rows.append([('Добавить файл', f'cfg:add:{key}'), ('Удалить последний', f'cfg:rm:{key}')])
    elif kind in ('video', 'mrpack'):
        rows.append([('Заменить' if S.one_file(key) else 'Загрузить', f'cfg:edit:{key}')])
    else:
        rows.append([('Изменить', f'cfg:edit:{key}')])
    if S.is_set(key):
        rows.append([('Сбросить' if S.default(key) not in (None, '', []) else 'Очистить', f'cfg:reset:{key}')])
    rows.append([('← Назад', 'nav:back')])
    return await D.safe_edit(bot, chat, uid, text, mk(rows), state)


async def render(screen: str, payload: dict, bot, chat, uid, state):
    if screen in ('build', 'build_pirate', 'build_license'):
        return await show_build(screen, bot, chat, uid, state)
    if screen == 'server_info':
        return await show_server(bot, chat, uid, state)
    if screen == 'cfg_tab':
        tab = payload.get('tab')
        return await show_tab(bot, chat, uid, state, tab) if tab in S.TABS else await D.denied(bot, chat, uid, state)
    if screen == 'cfg_field':
        key = payload.get('key')
        return await show_field(bot, chat, uid, state, key) if key in S.FIELDS else await D.denied(bot, chat, uid, state)


SCREENS = ('build', 'build_pirate', 'build_license', 'server_info', 'cfg_tab', 'cfg_field')


async def cfg_callback(bot, chat, uid, state, p: list[str]):
    if not auth.is_main_admin(uid):
        return await D.denied(bot, chat, uid, state)
    action = p[1] if len(p) > 1 else ''
    arg = ':'.join(p[2:])
    if action == 'tab':
        if arg not in S.TABS:
            return
        await D.push_screen(state, 'cfg_tab', {'tab': arg})
        return await show_tab(bot, chat, uid, state, arg)
    key = arg
    if key not in S.FIELDS:
        return
    spec = S.FIELDS[key]
    if action == 'f':
        await D.push_screen(state, 'cfg_field', {'key': key})
        return await show_field(bot, chat, uid, state, key)
    if action == 'tog' and spec['kind'] == 'bool':
        new = not bool(S.get(key)); S.put(key, new, uid)
        D.log_admin_action(uid, 'изменил настройку', None, f'{key}: {"вкл" if new else "выкл"}')
        if key.startswith('miniapp.'): await D.on_settings_changed(bot, key)
        return await show_tab(bot, chat, uid, state, spec['tab'])
    if action == 'cyc' and spec['kind'] == 'choice':
        order = list(spec['choices']); cur = S.get(key)
        new = order[(order.index(cur) + 1) % len(order)] if cur in order else order[0]
        S.put(key, new, uid)
        D.log_admin_action(uid, 'изменил настройку', None, f'{key}: {new}')
        return await show_tab(bot, chat, uid, state, spec['tab'])
    if action in ('edit', 'add'):
        if (action == 'add') != (spec['kind'] == 'files'):
            return
        await D.set_input(state, 'cfg_add' if action == 'add' else 'cfg_set', key, spec['kind'], 'cfg_field', {'key': key})
        return await D.safe_edit(bot, chat, uid, _PROMPTS[spec['kind']], mk([[('← Назад', 'nav:back')]]), state)
    if action == 'rm' and spec['kind'] == 'files':
        items = S.files(key)
        if items:
            items.pop(); S.put(key, items, uid)
            D.log_admin_action(uid, 'удалил вложение', None, key)
        return await show_field(bot, chat, uid, state, key)
    if action == 'reset':
        S.reset(key)
        D.log_admin_action(uid, 'сбросил настройку', None, key)
        if key.startswith('miniapp.'): await D.on_settings_changed(bot, key)
        return await show_field(bot, chat, uid, state, key)


# ---------------------------------------------------------------- admin input (text and media)
CFG_ACTIONS = {'cfg_set', 'cfg_add'}


def item_from_message(m: Message) -> dict | None:
    if m.video:
        v = m.video
        return dict(type='video', file_id=v.file_id, unique_id=v.file_unique_id, name=v.file_name, duration=v.duration,
                    width=v.width, height=v.height, size=v.file_size, has_thumb=bool(v.thumbnail))
    if m.animation:
        a = m.animation
        return dict(type='animation', file_id=a.file_id, unique_id=a.file_unique_id, name=a.file_name, size=a.file_size)
    if m.audio:
        a = m.audio
        return dict(type='audio', file_id=a.file_id, unique_id=a.file_unique_id, name=a.file_name or a.title, size=a.file_size)
    if m.photo:
        ph = m.photo[-1]
        return dict(type='photo', file_id=ph.file_id, unique_id=ph.file_unique_id, name='фото', width=ph.width, height=ph.height, size=ph.file_size)
    if m.document:
        d = m.document
        return dict(type='document', file_id=d.file_id, unique_id=d.file_unique_id, name=d.file_name, size=d.file_size)
    return None


async def probe_file_id(bot: Bot, chat: int, file_id: str, kinds: list[str]) -> dict | None:
    """Verify a typed file_id by sending it silently to the admin, then delete the probe."""
    for kind in kinds:
        try:
            msg = await _send_by_kind(bot, chat, kind, file_id, silent=True)
        except Exception:
            continue
        item = item_from_message(msg)
        try:
            await bot.delete_message(chat, msg.message_id)
        except Exception:
            pass
        if item:
            return item
    return None


MAX_VIDEO_BYTES = 2000 * 1024 * 1024  # Telegram's 2 GB limit for files users upload


async def _extract_item(message: Message, kind: str) -> tuple[dict | None, str]:
    typed = (message.text or '').strip()
    item = item_from_message(message)
    if item is None and typed and ' ' not in typed and len(typed) >= 20:
        kinds = {'video': ['video'], 'mrpack': ['document']}.get(kind, ['document', 'video', 'photo', 'audio', 'animation'])
        item = await probe_file_id(message.bot, message.chat.id, typed, kinds)
        if item is None:
            return None, 'Telegram не принял этот file_id (он должен быть получен этим же ботом и подходить по типу).'
    if item is None:
        return None, _PROMPTS[kind]
    if kind == 'video':
        if item['type'] != 'video':
            return None, 'Нужно видео. Отправьте его как видео, а не как файл.'
        if item.get('size') and item['size'] > MAX_VIDEO_BYTES:
            return None, 'Файл больше 2 ГБ — Telegram такой не примет.'
    elif kind == 'mrpack':
        if item['type'] != 'document' or not S.validate_mrpack_name(item.get('name')):
            return None, 'Нужен файл с расширением .mrpack, отправленный как документ.'
    return item, ''


async def handle_cfg_input(message: Message, state, ctx: dict):
    bot, chat, uid = message.bot, message.chat.id, message.from_user.id
    if not auth.is_main_admin(uid):
        await state.clear(); await D.delete_input(message)
        return await D.denied(bot, chat, uid, state)
    key = (ctx.get('payload') or {}).get('key')
    spec = S.FIELDS.get(key)
    if not spec:
        await state.clear(); await D.delete_input(message)
        return await D.home(bot, chat, uid, state)
    kind = spec['kind']; raw = message.text or ''
    value, err = None, ''
    try:
        if kind == 'text':
            ok, value, err = S.validate_text(raw); err = '' if ok else err
        elif kind == 'url':
            ok, value, err = S.validate_url(raw); err = '' if ok else err
        elif kind == 'lines':
            ok, value, err = S.parse_lines(raw); err = '' if ok else err
        elif kind == 'chat_id':
            ok, value, err = S.validate_chat_id(raw); err = '' if ok else err
        elif kind == 'int':
            ok, value, err = S.validate_int(raw, spec.get('min', 0), spec.get('max', 10**9)); err = '' if ok else err
        elif kind in ('video', 'mrpack', 'files'):
            value, err = await _extract_item(message, kind)
            if not err and kind == 'files' and len(S.files(key)) >= S.MAX_ATTACHMENTS:
                err = f'Уже {S.MAX_ATTACHMENTS} вложений — удалите последнее или сбросьте список.'
        else:
            err = 'Это поле нельзя изменить вводом.'
    except Exception as exc:
        log.exception('cfg input failed: %s', key)
        err = f'Не удалось обработать ввод: {exc}'
    if err:
        await D.delete_input(message)
        return await D.safe_edit(bot, chat, uid, f'<b>Некорректный ввод</b>\n{D.esc(err)}', mk([[('← Назад', 'nav:back')]]), state)
    if kind == 'files':
        items = S.files(key); items.append(value); value = items
    S.put(key, value, uid)
    D.log_admin_action(uid, 'изменил настройку', None, key)
    if key.startswith('miniapp.'): await D.on_settings_changed(bot, key)
    data = await state.get_data(); stack = list(data.get('navigation_stack') or [])
    if stack and stack[-1].get('screen') == 'input':
        stack.pop()
        await state.update_data(navigation_stack=stack, last_screen=stack[-1].get('screen') if stack else None)
    await state.set_state(None); await state.update_data(input_context=None)
    await D.delete_input(message)
    return await show_field(bot, chat, uid, state, key)


# ---------------------------------------------------------------- group triggers
_guard = S.ReplyGuard()


def is_trigger_message(message: Message) -> bool:
    """Filter: only the configured group is handled; every other chat is untouched."""
    if message.chat.type not in ('group', 'supergroup'):
        return False
    group_id = S.get('trg.group_id')
    return bool(S.get('trg.enabled')) and group_id is not None and message.chat.id == int(group_id)


async def handle_trigger_message(message: Message, bot: Bot) -> bool:
    user = message.from_user
    if not user or user.is_bot or user.id == bot.id:
        return False  # never answer bots (including ourselves) - no loops
    if message.via_bot or message.sender_chat or getattr(message, 'is_automatic_forward', False):
        return False
    hit = S.match_trigger(message.text or message.caption or '', S.get('trg.triggers'), S.get('trg.mode'))
    reply = S.get('trg.reply')
    if not hit or not isinstance(reply, str) or not reply.strip():
        return False
    if not _guard.allow(message.chat.id, message.message_id, time.monotonic(), float(S.get('trg.cooldown') or 0)):
        return False
    markup = None
    if S.get('trg.button'):
        try:
            username = (await bot.me()).username
        except Exception:
            username = None
        if username:
            markup = mk([[(_label('trg.button_label'), 'url', f'https://t.me/{username}')]])
    try:
        await message.reply(reply, reply_markup=markup)
        return True
    except Exception:
        log.exception('trigger reply failed: chat=%s message=%s', message.chat.id, message.message_id)
        return False


# ---------------------------------------------------------------- reaction marks
def marked_html(base_html: str) -> str:
    return f'{base_html}\n\n{html.escape(_label("mark.text") or "✅ отмечено")}'


async def _edit_notice(bot: Bot, chat_id: int, message_id: int, text: str) -> None:
    try:
        await bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, parse_mode='HTML', disable_web_page_preview=True)
    except TelegramBadRequest as e:
        if 'not modified' not in str(e).lower():
            raise


async def handle_reaction(event: MessageReactionUpdated, bot: Bot) -> str:
    """Admin reaction on a tracked nick message -> add the mark exactly once.
    Returns what happened (handy for logs/tests)."""
    if not S.get('mark.enabled'):
        return 'disabled'
    user = event.user
    if user is None or user.is_bot or not auth.is_admin(user.id):
        return 'ignored'
    row = S.nick_notice(event.chat.id, event.message_id)
    if row is None:
        return 'untracked'
    chat_id, message_id = int(row['chat_id']), int(row['message_id'])
    if event.new_reaction:  # the admin now has a reaction on the message
        if not S.claim_mark(chat_id, message_id, user.id):
            return 'already-marked'
        try:
            await _edit_notice(bot, chat_id, message_id, marked_html(row['base_html']))
        except Exception:
            S.revert_mark(chat_id, message_id, False, None)
            log.exception('could not add mark: chat=%s message=%s', chat_id, message_id)
            return 'edit-failed'
        try:
            app = execute('SELECT answers FROM applications WHERE user=?', (int(row['user_id']),), one=True)
            answers = __import__('json').loads(app['answers'] or '{}') if app else {}
            nick = str(answers.get('nick') or '').strip()
            if nick:
                await bot.send_message(int(row['user_id']), f'Вас добавили в вайтлист: <b>{html.escape(nick)}</b>', parse_mode='HTML')
        except Exception:
            log.exception('could not notify user about whitelist mark: user=%s', row['user_id'])
        log.info('nick notice marked: chat=%s message=%s admin=%s', chat_id, message_id, user.id)
        return 'marked'
    if S.get('mark.unmark') and S.claim_unmark(chat_id, message_id, user.id):
        try:
            await _edit_notice(bot, chat_id, message_id, row['base_html'])
        except Exception:
            S.revert_mark(chat_id, message_id, True, user.id)
            log.exception('could not remove mark: chat=%s message=%s', chat_id, message_id)
            return 'edit-failed'
        return 'unmarked'
    return 'noop'
