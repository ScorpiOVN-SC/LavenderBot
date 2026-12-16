"""Pure-ish builders for newly unified screens. Builders return (HTML text, markup)."""
from __future__ import annotations
import json
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo


def make_kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [(InlineKeyboardButton(text=str(label), web_app=WebAppInfo(url=str(data)[7:])) if str(data).startswith('webapp:')
          else InlineKeyboardButton(text=str(label), callback_data=str(data))) for label, data in row]
        for row in rows
    ])


async def build_questions_menu(bot, chat_id, uid, state, payload):
    from db import execute
    from validation import normalize_choices
    page = max(0, int(payload.get('page', 0)))
    items = execute('SELECT question_key,question_text,display_text,question_type,choices FROM questions ORDER BY order_num,id', all=True) or []
    size = 6; pages = max(1, (len(items)+size-1)//size); page = min(page, pages-1)
    rows = []
    for q in items[page*size:(page+1)*size]:
        typ = (q['question_type'] or 'text').strip().lower()
        label = f"{q['question_key']} | {typ} | {q['display_text']}"
        if typ == 'choice':
            labels = normalize_choices(q['choices'])
            if labels: label += ' [' + ' / '.join(labels) + ']'
        rows.append([(label[:55], f"q:item:{q['question_key']}")])
    rows.append([('Добавить', 'q:add')])
    if pages > 1:
        pager = []
        if page > 0: pager.append(('←', f'q:page:{page-1}'))
        pager.append((f'{page+1}/{pages}', 'noop'))
        if page + 1 < pages: pager.append(('→', f'q:page:{page+1}'))
        rows.append(pager)
    rows.append([('← Назад', 'nav:back')])
    return '<b>Вопросы</b>\n\nВыберите вопрос:', make_kb(rows)


async def build_rcon_settings(bot, chat_id, uid, state, payload):
    from db import execute
    row = execute('SELECT is_enabled FROM rcon_settings ORDER BY id LIMIT 1', one=True)
    enabled = bool(row['is_enabled']) if row else False
    import os, html
    host = html.escape(os.getenv('RCON_HOST', '') or 'не задан')
    port = os.getenv('RCON_PORT', '25575')
    command = os.getenv('RCON_WHITELIST_COMMAND', 'whitelist add {nick}')
    text = (f'<b>Настройка RCON</b>\nСтатус: {"Включено" if enabled else "Выключено"}'
            f'\nХост: {host} | Порт: {port}\nКоманда whitelist: {command}')
    rows = [[('Выключить' if enabled else 'Включить', 'rcon:toggle')],
            [('Проверить соединение', 'rcon:test')],
            [('Показать текущий вайтлист', 'rcon:list')],
            [('← Назад', 'nav:back')]]
    return text, make_kb(rows)


async def build_admin_menu(bot, chat_id, uid, state, payload):
    from db import execute
    import auth
    import settings_store
    rows = [[('Начать проверку','app:review:0'),('Поиск заявок','app:search')]]
    if settings_store.miniapp_active(): rows.insert(0,[('Открыть мини-приложение','webapp:'+settings_store.miniapp_url())])
    if auth.is_main_admin(uid):
        rows += [[('Вопросы','q:list:0'),('Тексты','txt:list:0')],
                 [('Админы','adm:list:0'),('Чёрный список','bl:list:0')],
                 [('Шаблоны отказа','tpl:list:0'),('Приглашения','inv:menu')],
                 [('Настройка заявок','app:settings'),('Настройка RCON','rcon:menu')],
                 [('Недавние действия','ownerlog:menu')],
                 [('Сборка','cfg:tab:build'),('Видео «О сервере»','cfg:tab:video')],
                 [('Триггеры в группе','cfg:tab:trg'),('Пометка «отмечено»','cfg:tab:mark')],
                 [('Мини-приложение','cfg:tab:miniapp')]]
    return '<b>Lavender Park / Панель управления</b>', make_kb(rows)


async def build_main_menu(bot, chat_id, uid, state, payload):
    from db import execute
    import auth, settings_store
    if settings_store.miniapp_active() and not auth.is_admin(uid):
        return ('<b>Lavender Park</b>\n\nВсе функции бота теперь в мини-приложении. Нажмите «Открыть».',
                make_kb([[('Открыть','webapp:'+settings_store.miniapp_url())]]))
    row = execute('SELECT state FROM applications WHERE user=?',(uid,),one=True)
    status = row['state'] if row else 'created'
    blacklisted = bool(execute('SELECT 1 FROM blacklist WHERE user_id=?',(uid,),one=True))
    setting = execute('SELECT is_open FROM applications_settings LIMIT 1',one=True)
    opened = bool(setting['is_open']) if setting else True
    rows = [[('О сервере','menu:server')]]
    if blacklisted: rows.insert(0,[('Информация о заявке','menu:status')])
    elif status == 'applied': rows.insert(0,[('Получить ссылку','inv:get')]); rows.append([('Сборка','build:open')]); rows.append([('Информация о заявке','menu:status')])
    elif not blacklisted and status in ('sended','canceled_final'): rows.append([('Информация о заявке','menu:status')])
    elif not blacklisted and status == 'canceled' and opened: rows.insert(0,[('Подать заново','app:start')])
    elif not blacklisted and status == 'canceled': rows.append([('Информация о заявке','menu:status')])
    elif not blacklisted and opened: rows.insert(0,[('Подать заявку','app:start')])
    elif not blacklisted: rows.insert(0,[('Приём заявок закрыт','menu:closed')])
    profile=execute('SELECT first_name FROM bot_users WHERE user_id=?',(uid,),one=True)
    name=profile['first_name'] if profile and profile['first_name'] else 'пользователь'
    import html
    return f'<b>Lavender Park</b>\n\nЗдравствуйте, {html.escape(name)}!', make_kb(rows)


SCREENS = {
    'main_menu': build_main_menu,
    'admin_menu': build_admin_menu,
    'questions_menu': build_questions_menu,
    'rcon_settings': build_rcon_settings,
}
