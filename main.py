from __future__ import annotations
import asyncio, html, json, logging, os, re, sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

# Load configuration before importing project modules. db.py reads its paths
# during import, so the environment must be prepared first. /data/.env, when it
# exists, is the single authoritative file (see envconfig.py); the project-local
# .env is only a fallback for setups without /data/.env.
PROJECT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import envconfig
ENV_FILES_LOADED, ENV_SOURCES = envconfig.load_env(PROJECT_DIR)
ENV_FILE = envconfig.DATA_ENV_PATH if envconfig.DATA_ENV_PATH.is_file() else (PROJECT_DIR / '.env')

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, ChatJoinRequest, ChatMemberUpdated, ReplyKeyboardRemove, MessageReactionUpdated
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram import Router
import db
from db import execute, transaction
import auth, invites
from spam import check_spam
from validation import validate_answer, validate_application_answers, normalize_choices
import navigation, screens, rcon, features, webapp
import settings_store
from types import SimpleNamespace

TOKEN=os.getenv('API_TOKEN','').strip()
JOIN_NOTICE_TOPIC_ID_RAW=os.getenv('JOIN_NOTICE_TOPIC_ID','').strip()
try:
    JOIN_NOTICE_TOPIC_ID=int(JOIN_NOTICE_TOPIC_ID_RAW) if JOIN_NOTICE_TOPIC_ID_RAW else None
except ValueError:
    JOIN_NOTICE_TOPIC_ID=None
MAIN_ADMINS={int(x) for x in os.getenv('MAIN_ADMINS','5479947797,1301864145').split(',') if x.strip().isdigit()}
APPROVED_GROUP_ID=int(os.getenv('APPROVED_GROUP_ID','-1003953845640'))
APPROVED_TOPIC_ID=int(os.getenv('APPROVED_TOPIC_ID','122708'))
ANSWER_NUMBER_MIN=int(os.getenv('ANSWER_NUMBER_MIN','0'))
ANSWER_NUMBER_MAX=int(os.getenv('ANSWER_NUMBER_MAX','999'))
auth.MAIN_ADMINS=MAIN_ADMINS
db.MAIN_ADMINS=sorted(MAIN_ADMINS)
logging.basicConfig(level=os.getenv('LOG_LEVEL','INFO'),format='%(asctime)s %(levelname)s %(name)s: %(message)s')
log=logging.getLogger('lavender')
if not ENV_FILE.is_file():
    log.warning('Environment file not found: %s', ENV_FILE)
elif not JOIN_NOTICE_TOPIC_ID_RAW:
    log.warning('JOIN_NOTICE_TOPIC_ID is empty. Checked config files: %s', ', '.join(ENV_FILES_LOADED) or 'none')
elif JOIN_NOTICE_TOPIC_ID is None or JOIN_NOTICE_TOPIC_ID <= 0:
    log.warning('JOIN_NOTICE_TOPIC_ID must be a positive integer. Checked config files: %s', ', '.join(ENV_FILES_LOADED) or 'none')
else:
    log.info('Loaded JOIN_NOTICE_TOPIC_ID=%s from %s', JOIN_NOTICE_TOPIC_ID, ENV_SOURCES.get('JOIN_NOTICE_TOPIC_ID', 'process environment'))
log.info('APPROVED_TOPIC_ID=%s from %s; config files used: %s', APPROVED_TOPIC_ID, ENV_SOURCES.get('APPROVED_TOPIC_ID', 'default/process environment'), ', '.join(ENV_FILES_LOADED) or 'none')

class Form(StatesGroup): waiting_for_input=State()
router=Router()

# ---------- safe rendering and persistent one-message window ----------
def strip_emoji(value:Any)->str:
    text='' if value is None else str(value)
    return re.sub(r'[\U0001F1E0-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]', '', text)
def esc(v:Any)->str: return html.escape(strip_emoji(v),quote=True)
def person_name(uid:int, fallback:str|None=None)->str:
    """Resolve a human-readable name; never expose @username as link text."""
    profile=execute('SELECT first_name,last_name,display_name FROM bot_users WHERE user_id=?',(uid,),one=True)
    if profile:
        name=profile['display_name'] or ' '.join(x for x in (profile['first_name'],profile['last_name']) if x)
        if name and name.strip() and not name.strip().startswith('@'):
            return name.strip()
    admin=execute('SELECT first_name,last_name,display_name FROM admins WHERE user_id=?',(uid,),one=True)
    if admin:
        name=admin['display_name'] or ' '.join(x for x in (admin['first_name'],admin['last_name']) if x)
        if name and name.strip() and not name.strip().startswith('@'):
            return name.strip()
    candidate=(fallback or '').strip()
    if candidate and not candidate.startswith('@') and not candidate.isdigit():
        return candidate
    return 'Администратор' if auth.is_admin(uid) else 'Пользователь'

def user_mention(uid:int, name:str|None=None)->str:
    """A hidden account link whose visible text is the person's display name."""
    return f'<a href="tg://user?id={int(uid)}">{esc(person_name(int(uid),name))}</a>'
def username_label(tag:str|None,uid:int)->str: return person_name(uid)

def admin_label(uid:int)->str:
    return person_name(uid, 'Администратор')

def reviewer_for_application(row):
    """Use current application fields, falling back to the most recent history event."""
    reviewer=row['reviewed_by'] if 'reviewed_by' in row.keys() else None
    reviewed_at=row['reviewed_at'] if 'reviewed_at' in row.keys() else None
    if not reviewer and row['state'] in ('applied','canceled','canceled_final'):
        hist=execute('SELECT reviewed_by,reviewed_at FROM application_history WHERE user_id=? AND reviewed_by IS NOT NULL ORDER BY id DESC LIMIT 1',(row['user'] if 'user' in row.keys() else row['user_id'],),one=True)
        if hist: reviewer=hist['reviewed_by']; reviewed_at=reviewed_at or hist['reviewed_at']
    return (int(reviewer),reviewed_at) if reviewer else (None,reviewed_at)
def kb(rows:list[list[tuple[str,str]]])->InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=strip_emoji(t),callback_data=d) for t,d in row] for row in rows])

def profile_button(uid:int)->InlineKeyboardButton:
    return InlineKeyboardButton(text='Открыть профиль', url=f'tg://user?id={int(uid)}')

def kb_with_profile(rows:list[list[tuple[str,str]]], uid:int)->InlineKeyboardMarkup:
    markup=kb(rows)
    markup.inline_keyboard.append([profile_button(uid)])
    return markup
def nav(back:str|None=None)->list[list[tuple[str,str]]]:
    # The stack is the only return destination; legacy back arguments are ignored.
    return [[('← Назад','nav:back')]]

def pager(page:int,total_items:int,size:int,namespace:str)->list[tuple[str,str]]:
    pages=max(1,(total_items+size-1)//size)
    page=max(0,min(int(page),pages-1))
    if pages<=1: return []
    row=[]
    if page>0: row.append(('←',f'{namespace}:page:{page-1}'))
    row.append((f'{page+1}/{pages}','noop'))
    if page+1<pages: row.append(('→',f'{namespace}:page:{page+1}'))
    return row

def touch_user(user):
    if not user: return
    uid=int(user.id); username=getattr(user,'username',None); first=getattr(user,'first_name',None); last=getattr(user,'last_name',None)
    display=' '.join(x for x in (first,last) if x) or (('@'+username) if username else str(uid))
    execute('INSERT INTO bot_users(user_id,username,first_name,last_name,display_name,last_seen) VALUES(?,?,?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,first_name=excluded.first_name,last_name=excluded.last_name,display_name=excluded.display_name,last_seen=CURRENT_TIMESTAMP',(uid,username,first,last,display))
    if auth.is_admin(uid):
        execute('UPDATE admins SET tag=?,first_name=?,last_name=?,display_name=?,last_seen=CURRENT_TIMESTAMP WHERE user_id=?',(username,first,last,display,uid))

def get_session(chat_id:int,uid:int):
    return execute('SELECT anchor_message_id FROM ui_sessions WHERE chat_id=? AND user_id=?',(chat_id,uid),one=True)
def set_anchor(chat_id:int,uid:int,mid:int):
    execute('INSERT INTO ui_sessions(chat_id,user_id,anchor_message_id,updated_at) VALUES(?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(chat_id,user_id) DO UPDATE SET anchor_message_id=excluded.anchor_message_id,updated_at=CURRENT_TIMESTAMP',(chat_id,uid,mid))
async def safe_edit(bot:Bot,chat_id:int,uid:int,text:str,markup:InlineKeyboardMarkup|None,state:FSMContext|None=None):
    text=strip_emoji(text)
    if state:
        await features.cleanup_for_screen(bot,chat_id,uid,state)
        data=await state.get_data()
        try: kb_dump=markup.model_dump(exclude_none=True) if markup else None
        except Exception: kb_dump=str(markup)
        if data.get('last_rendered_text') == text and data.get('last_rendered_kb') == kb_dump:
            return data.get('anchor_message_id')
    row=get_session(chat_id,uid); mid=row['anchor_message_id'] if row else None
    if mid:
        try:
            await bot.edit_message_text(chat_id=chat_id,message_id=mid,text=text,reply_markup=markup,parse_mode=ParseMode.HTML,disable_web_page_preview=True)
            if state:
                try: kb_dump=markup.model_dump(exclude_none=True) if markup else None
                except Exception: kb_dump=str(markup)
                await state.update_data(last_rendered_text=text,last_rendered_kb=kb_dump,anchor_message_id=mid)
            return mid
        except TelegramBadRequest as e:
            msg=str(e).lower()
            if 'message is not modified' in msg:
                if state:
                    try: kb_dump=markup.model_dump(exclude_none=True) if markup else None
                    except Exception: kb_dump=str(markup)
                    await state.update_data(last_rendered_text=text,last_rendered_kb=kb_dump,anchor_message_id=mid)
                return mid
            log.warning('safe_edit failed for %s/%s: %s', chat_id, mid, e)
            if 'message to edit not found' not in msg and 'message_id_invalid' not in msg: raise
        except Exception as e:
            log.warning('safe_edit failed for %s/%s: %s',chat_id,mid,e)
            raise
    sent=await bot.send_message(chat_id,text,reply_markup=markup,parse_mode=ParseMode.HTML,disable_web_page_preview=True)
    set_anchor(chat_id,uid,sent.message_id)
    if state:
        try: kb_dump=markup.model_dump(exclude_none=True) if markup else None
        except Exception: kb_dump=str(markup)
        await state.update_data(anchor_message_id=sent.message_id,last_rendered_text=text,last_rendered_kb=kb_dump)
    return sent.message_id
async def render(target:Message|CallbackQuery,uid:int,text:str,markup,state:FSMContext|None=None):
    chat_id=target.chat.id if isinstance(target,Message) else target.message.chat.id
    return await safe_edit(target.bot,chat_id,uid,text,markup,state)
async def delete_input(message:Message):
    try: await message.delete()
    except (TelegramBadRequest,TelegramForbiddenError): pass

async def remove_legacy_keyboard(bot:Bot,chat_id:int,uid:int):
    """One-time removal of a ReplyKeyboard left by the previous bot version."""
    row=execute('SELECT legacy_keyboard_removed FROM bot_users WHERE user_id=?',(uid,),one=True)
    if row and row['legacy_keyboard_removed']:
        return
    try:
        msg=await bot.send_message(chat_id,'\u2063',reply_markup=ReplyKeyboardRemove(remove_keyboard=True))
        execute('UPDATE bot_users SET legacy_keyboard_removed=1 WHERE user_id=?',(uid,))
        try: await msg.delete()
        except (TelegramBadRequest,TelegramForbiddenError): pass
    except Exception:
        log.exception('Could not remove legacy reply keyboard for %s',uid)
async def push_screen(state:FSMContext,screen:str,payload:dict|None=None):
    return await navigation.push(state,screen,payload)
async def back_screen(state:FSMContext):
    return await navigation.back(state)
async def render_screen(screen:str,payload:dict,bot:Bot,chat:int,uid:int,state:FSMContext):
    payload=payload or {}
    if screen in ('main_menu','admin_menu','questions_menu','rcon_settings'):
        return await navigation.render_screen(screen,payload,registry=screens.SCREENS,bot=bot,chat_id=chat,uid=uid,state=state,safe_edit=safe_edit)
    if screen in features.SCREENS: return await features.render(screen,payload,bot,chat,uid,state)
    if screen=='questions': return await show_questions_menu(bot,chat,uid,state,int(payload.get('page',0)))
    if screen in ('application_card','approval_result'): return await show_application_card(bot,chat,uid,state,int(payload.get('target',0)))
    if screen=='question_item': return await show_question_item(bot,chat,uid,state,payload.get('key'))
    if screen=='texts': return await show_texts_menu(bot,chat,uid,state,int(payload.get('page',0)))
    if screen=='text_item': return await show_text_item(bot,chat,uid,state,payload.get('key'))
    if screen=='admins': return await show_admins(bot,chat,uid,state,int(payload.get('page',0)))
    if screen=='admin_item': return await show_admin_item(bot,chat,uid,state,int(payload.get('target',0)))
    if screen=='blacklist': return await show_blacklist(bot,chat,uid,state,int(payload.get('page',0)))
    if screen=='blacklist_item': return await show_blacklist_item(bot,chat,uid,state,int(payload.get('target',0)))
    if screen=='templates': return await show_templates(bot,chat,uid,state,int(payload.get('page',0)))
    if screen=='template_item': return await show_template_item(bot,chat,uid,state,int(payload.get('target',0)))
    if screen=='invites': return await show_invites(bot,chat,uid,state)
    if screen=='recent_actions': return await show_recent_actions(bot,chat,uid,state,int(payload.get('page',0)))
    if screen=='search_results':
        data=await state.get_data(); return await show_search_results(bot,chat,uid,state,data.get('search_query',''),int(data.get('search_page',0)))
    log.error('Unknown screen %r; falling back to root',screen)
    return await home(bot,chat,uid,state)
async def set_input(state:FSMContext,action:str,field:str,input_kind:str,return_to:str,payload:dict|None=None):
    data=await state.get_data(); stack=list(data.get('navigation_stack') or [])
    if stack and stack[-1].get('screen')=='input': stack.pop()
    stack.append({'screen':'input','payload':{'return_to':return_to,'payload':payload or {}}})
    if len(stack)>20: stack=stack[-20:]; log.warning('navigation stack exceeded 20; trimming oldest entries')
    from navigation import payload_hash
    await state.update_data(navigation_stack=stack,last_screen='input',last_payload_hash=payload_hash({'return_to':return_to,'payload':payload or {}}))
    await state.set_state(Form.waiting_for_input)
    await state.update_data(input_context={'action':action,'field':field,'input_kind':input_kind,'return_to':return_to,'payload':payload or {}})

# ---------- database-backed business helpers ----------
def app_row(uid:int): return execute('SELECT * FROM applications WHERE user=?',(uid,),one=True)
def questions(): return execute('SELECT question_key,question_text,display_text FROM questions ORDER BY order_num,id',all=True) or []
def question_rows(): return execute("SELECT question_key,question_text,display_text,COALESCE(question_type,'text') question_type,choices FROM questions ORDER BY order_num,id",all=True) or []
def get_answers(user_id:int)->dict:
    row=app_row(user_id)
    try: return json.loads(row['answers'] or '{}') if row else {}
    except (TypeError,ValueError): return {}
def get_text(key:str,**values):
    r=execute('SELECT text_content,parse_mode FROM texts WHERE text_key=?',(key,),one=True)
    val=r['text_content'] if r else 'Текст не задан'
    for k,v in values.items(): val=val.replace('{'+k+'}',str(v))
    return val


def safe_rich_html(value:str)->str:
    """Allow a small Telegram HTML formatting subset; remove all other tags/attributes."""
    value=str(value or '')
    value=re.sub(r'<(?!/?(?:b|strong|i|em|u|s|del|code|pre|a|br)(?:\s|>|/))[^>]*>', '', value, flags=re.I)
    def clean_anchor(match):
        href=match.group(1) or ''
        if not href.startswith(('https://','http://','tg://')): return '<a>'
        return f'<a href="{html.escape(href, quote=True)}">'
    value=re.sub(r'<a\s+href=["\']([^"\']*)["\']\s*>', clean_anchor, value, flags=re.I)
    value=re.sub(r'<(b|strong|i|em|u|s|del|code|pre|br)(?:\s+[^>]*)?>', lambda m: '<'+m.group(1).lower()+('>' if m.group(1).lower()!='br' else '/>'), value, flags=re.I)
    value=re.sub(r'</(b|strong|i|em|u|s|del|code|pre|a)\s*>', lambda m: '</'+m.group(1).lower()+'>', value, flags=re.I)
    return value

def format_display_html(template:str, answer)->str:
    marker='LPANSWERPLACEHOLDER'
    safe=safe_rich_html(str(template or '').replace('{answer}', marker))
    return safe.replace(marker, html.escape(str(answer)))

def app_status(uid:int)->str:
    r=app_row(uid); return r['state'] if r else 'created'
def save_history(uid:int,tag:str|None,status:str,comment:str|None,answers:str|None,admin:int|None):
    execute('INSERT INTO application_history(user_id,tag,state,comment,answers,reviewed_by,reviewed_at) VALUES(?,?,?,?,?,?,?)',(uid,tag,status,comment,answers,admin,datetime.now(timezone.utc).isoformat()))

def log_admin_action(admin_id:int, action:str, target_id:int|None=None, details:str|None=None):
    try:
        execute('INSERT INTO admin_action_log(admin_id,action,target_id,details) VALUES(?,?,?,?)',
                (int(admin_id),str(action)[:120],int(target_id) if target_id is not None else None,str(details)[:350] if details else None))
    except Exception:
        log.exception('Could not write admin action log: admin_id=%s action=%s',admin_id,action)

def lock_app(uid:int,admin_id:int)->tuple[bool,int|None]:
    now=datetime.now(timezone.utc)
    try: lock_minutes=max(1,min(240,int(settings_store.get('review.lock_minutes'))))
    except Exception: lock_minutes=15
    stale=(now-timedelta(minutes=lock_minutes)).isoformat()
    with transaction(immediate=True) as c:
        row=c.execute('SELECT locked_by,locked_at FROM applications WHERE user=?',(uid,)).fetchone()
        if not row: return False,None
        if row['locked_by'] and row['locked_at'] and row['locked_at']>stale and row['locked_by']!=admin_id: return False,row['locked_by']
        c.execute('UPDATE applications SET locked_by=?,locked_at=? WHERE user=?',(admin_id,now.isoformat(),uid))
        return True,admin_id

def unlock_app(uid:int,admin_id:int|None=None):
    if admin_id is None: execute('UPDATE applications SET locked_by=NULL,locked_at=NULL WHERE user=?',(uid,))
    else: execute('UPDATE applications SET locked_by=NULL,locked_at=NULL WHERE user=? AND locked_by=?',(uid,admin_id))

async def user_is_chat_member(bot:Bot, uid:int, state:FSMContext, force:bool=False)->bool:
    settings=invites.settings(); chat_id=settings.get('chat_id')
    if not chat_id: return False
    data=await state.get_data(); cached=data.get('in_chat') or {}
    now=asyncio.get_running_loop().time()
    if not force and cached.get('chat_id')==str(chat_id) and now-cached.get('checked_at',0)<60:
        return bool(cached.get('value'))
    value=False
    try:
        member=await bot.get_chat_member(chat_id=int(chat_id),user_id=uid)
        value=member.status in ('member','administrator','creator')
    except TelegramBadRequest:
        value=False
    except Exception:
        log.exception('get_chat_member failed for %s',uid)
        value=False
    await state.update_data(in_chat={'chat_id':str(chat_id),'checked_at':now,'value':value})
    return value

async def show_already_member(bot,chat,uid,state):
    r=app_row(uid); rows=[]
    if r and r['state'] in ('sended','applied','canceled','canceled_final'):
        rows.append([('Информация о заявке','menu:status')])
    rows += nav()
    return await safe_edit(bot,chat,uid,'Вы уже являетесь участником чата.\nПодача заявки недоступна.',kb(rows),state)

# ---------- screen renderers ----------
async def home(bot,chat_id,uid,state):
    previous=await state.get_data(); cached_membership=previous.get('in_chat')
    await state.clear()
    screen='admin_menu' if auth.is_admin(uid) else 'main_menu'
    await navigation.reset(state,screen); await state.update_data(is_admin=auth.is_admin(uid),in_chat=cached_membership)
    result=await render_screen(screen,{},bot,chat_id,uid,state)
    if auth.is_admin(uid): await refresh_admin_pending_notice(bot,uid)
    return result

async def show_questions_menu(bot,chat,uid,state,page=0):
    if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
    return await render_screen('questions_menu',{'page':page},bot,chat,uid,state)
async def show_texts_menu(bot,chat,uid,state,page=0):
    if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
    items=execute('SELECT text_key,description FROM texts ORDER BY text_key',all=True) or []; size=8; pages=max(1,(len(items)+size-1)//size); page=max(0,min(int(page),pages-1))
    rows=[[(f"{r['description'] or r['text_key']} | {r['text_key']}"[:42],f'txt:item:{r["text_key"]}')] for r in items[page*size:(page+1)*size]]
    rows.append([('Изменить формат','txt:format')])
    pg=pager(page,len(items),size,'txt')
    if pg: rows.append(pg)
    rows+=nav()
    await safe_edit(bot,chat,uid,'<b>Тексты</b>',kb(rows),state)
async def show_admins(bot,chat,uid,state,page=0):
    if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
    rows=execute('SELECT user_id,tag,first_name,last_name,display_name FROM admins ORDER BY user_id',all=True) or []; size=8; pages=max(1,(len(rows)+size-1)//size); page=max(0,min(int(page),pages-1))
    buttons=[]
    for r in rows[page*size:(page+1)*size]:
        label=r['display_name'] or ((('@'+r['tag']) if r['tag'] else str(r['user_id'])))
        if r['tag']: label=f'{label} (@{r["tag"]})' if not str(label).startswith('@') else label
        if auth.is_main_admin(int(r['user_id'])): label=f'{label} [главный]'
        buttons.append([(str(label)[:48],f'adm:item:{r["user_id"]}')])
    buttons.append([('Добавить','adm:add'),('Удалить','adm:remove')])
    pg=pager(page,len(rows),size,'adm')
    if pg: buttons.append(pg)
    buttons+=nav()
    await safe_edit(bot,chat,uid,f'<b>Администраторы</b>\nВсего: {len(rows)}',kb(buttons),state)
async def show_blacklist(bot,chat,uid,state,page=0):
    if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
    items=execute('SELECT user_id,tag,reason FROM blacklist ORDER BY added_at DESC',all=True) or []; size=8; pages=max(1,(len(items)+size-1)//size); page=max(0,min(int(page),pages-1))
    rows=[[(username_label(r['tag'],r['user_id']),f'bl:item:{r["user_id"]}')] for r in items[page*size:(page+1)*size]]
    rows += [[('Добавить','bl:add'),('Найти','bl:search')]]
    pg=pager(page,len(items),size,'bl')
    if pg: rows.append(pg)
    rows+=nav()
    await safe_edit(bot,chat,uid,f'<b>Чёрный список</b>\nВсего: {len(items)}',kb(rows),state)
async def show_templates(bot,chat,uid,state,page=0):
    if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
    items=execute('SELECT id,template_text FROM decline_templates ORDER BY id DESC',all=True) or []; size=6; pages=max(1,(len(items)+size-1)//size); page=max(0,min(int(page),pages-1))
    rows=[[(f"#{r['id']} — {r['template_text'][:32]}",f'tpl:item:{r["id"]}')] for r in items[page*size:(page+1)*size]]
    rows.append([('Добавить','tpl:add')])
    pg=pager(page,len(items),size,'tpl')
    if pg: rows.append(pg)
    rows+=nav()
    await safe_edit(bot,chat,uid,'<b>Шаблоны отказа</b>',kb(rows),state)
async def show_recent_actions(bot,chat,uid,state,page=0):
    if not auth.is_main_admin(uid):
        return await denied(bot,chat,uid,state)
    size=5
    total_row=execute('SELECT COUNT(*) AS n FROM admin_action_log',one=True)
    total=int(total_row['n'] if total_row else 0)
    pages=max(1,(total+size-1)//size)
    page=max(0,min(int(page),pages-1))
    rows=execute('SELECT id,admin_id,action,target_id,details,created_at FROM admin_action_log ORDER BY id DESC LIMIT ? OFFSET ?',
                 (size,page*size),all=True) or []
    if not rows:
        body='<b>Недавние действия</b>\n\nЗаписей пока нет.'
    else:
        entries=[]
        for index,item in enumerate(rows):
            number=total-page*size-index
            actor=user_mention(item['admin_id'],admin_label(item['admin_id']))
            target=(f' — {user_mention(item["target_id"])}' if item['target_id'] else '')
            details=(f'\n   {esc(str(item["details"])[:250])}' if item['details'] else '')
            stamp=esc(str(item['created_at'] or '').replace('T',' ')[:16])
            entries.append(f'<b>{number}.</b> {actor} {esc(item["action"])}{target}{details}\n   <i>{stamp}</i>')
        body='<b>Недавние действия</b>\n\n'+'\n\n'.join(entries)
    buttons=[]
    if pages>1:
        pager_buttons=[]
        if page>0: pager_buttons.append(('←',f'ownerlog:page:{page-1}'))
        pager_buttons.append((f'{page+1}/{pages}','noop'))
        if page+1<pages: pager_buttons.append(('→',f'ownerlog:page:{page+1}'))
        buttons.append(pager_buttons)
    buttons+=nav()
    return await safe_edit(bot,chat,uid,body,kb(buttons),state)

async def show_invites(bot,chat,uid,state):
    if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
    s=invites.settings()
    has_nick=bool(execute("SELECT 1 FROM questions WHERE question_key='nick' LIMIT 1",one=True))
    # The feature is unavailable without the application field used as its payload.
    if not has_nick and s['join_topic_enabled']:
        execute('UPDATE invite_settings SET join_topic_enabled=0,updated_by=?',(uid,))
        s=invites.settings()
    rows=[[('Выкл' if s['enabled'] else 'Вкл','inv:toggle'),('Автоодобрение: '+('Вкл' if s['auto'] else 'Выкл'),'inv:auto')],[('Задать ID чата','inv:chat')]]
    if has_nick:
        rows.append([('Отправка уведомления: '+('Вкл' if s['join_topic_enabled'] else 'Выкл'),'inv:topic_toggle')])
    rows.append([('Сгенерировать ссылку','inv:generate'),('Показать ссылку','inv:show')])
    rows+=nav()
    topic_line=(f"\nОтправка уведомления после вступления: {'включена' if s['join_topic_enabled'] else 'выключена'}" + ('' if s['join_topic_id'] else '\n[!] В .env не задан JOIN_NOTICE_TOPIC_ID.') if has_nick else "\nУведомление недоступно — отсутствует вопрос с ключом <code>nick</code>.")
    await safe_edit(bot,chat,uid,f"<b>Приглашения</b>\n\nЧат: <code>{esc(s['chat_id'] or 'не задан')}</code>\nСсылки: {'включены' if s['enabled'] else 'выключены'}\nЗаявки на вступление: {'автоодобрение' if s['auto'] else 'обычная ссылка'}{topic_line}\nПоследняя ссылка: {esc(s['last_link'] or 'нет')}",kb(rows),state)
async def denied(bot,chat,uid,state): await safe_edit(bot,chat,uid,'Недостаточно прав.',kb(nav()),state)

async def show_app_question(bot,chat,uid,state):
    d=await state.get_data(); idx=max(0,int(d.get('app_index',0))); qs=question_rows()
    if idx>=len(qs): return await show_app_preview(bot,chat,uid,state)
    q=qs[idx]; key=q['question_key']; typ=(q['question_type'] or 'text').strip().lower()
    answers=d.get('app_answers',{}) or {}; current=answers.get(key)
    rows=[]
    if typ=='choice':
        choices=normalize_choices(q['choices'])
        for i in range(0,len(choices),2):
            rows.append([(str(choices[j])[:55],f'app:ans:{key}:{j}') for j in range(i,min(i+2,len(choices)))])
        await state.set_state(None); await state.update_data(input_context=None)
    else:
        await set_input(state,'application_answer',key,typ,'application_question',{'index':idx,'field':key})
    rows.append([('← Назад','app:back')])
    progress=f'Вопрос {idx+1}/{len(qs)} | тип: {typ}'
    prompt=f'<b>{esc(progress)}</b>\n\n{safe_rich_html(q["question_text"])}'
    if current not in (None,''): prompt+='\nТекущий ответ: '+esc(str(current))
    if typ!='choice': prompt+='\n\nВведите ответ отдельным сообщением. Сообщение будет удалено после обработки.'
    await safe_edit(bot,chat,uid,prompt,kb(rows),state)

async def show_app_preview(bot,chat,uid,state):
    d=await state.get_data(); answers=d.get('app_answers',{}) or {}; qs=question_rows()
    lines=['<b>Предпросмотр заявки</b>']
    for q in qs:
        value=answers.get(q['question_key'],'Не заполнено')
        lines.append(format_display_html(q['display_text'], value))
    await state.set_state(None); await state.update_data(input_context=None)
    preview_rows=[[('Отправить','app:submit')],[('← Назад','app:back'),('Отменить заявку','app:cancel')]]
    await safe_edit(bot,chat,uid,'\n\n'.join(lines),kb_with_profile(preview_rows, uid),state)

# ---------- universal input processor ----------
def valid_input(kind:str,value:str)->tuple[bool,Any,str]:
    v=value.strip()
    if not v: return False,None,'Значение не должно быть пустым.'
    if len(v)>3500: return False,None,'Слишком длинное значение. Максимум 3500 символов.'
    if kind in ('int','chat_id'):
        try: n=int(v)
        except ValueError: return False,None,'Введите целое число.'
        if kind=='int' and n<=0: return False,None,'ID должен быть положительным числом.'
        if kind=='chat_id' and (n==0 or abs(n)<10000): return False,None,'Укажите корректный числовой ID чата.'
        return True,n,''
    if kind=='tag':
        tag=v.removeprefix('@')
        if not re.fullmatch(r'[A-Za-z0-9_]{5,32}',tag): return False,None,'Некорректный username. Укажите @username или числовой ID.'
        return True,'@'+tag,''
    return True,v,''

async def handle_input(message:Message,state:FSMContext):
    uid=message.from_user.id; touch_user(message.from_user); data=await state.get_data(); ctx=data.get('input_context') or {}
    if not ctx:
        log.warning('Text input received without input_context: user_id=%s chat_id=%s state=%s text=%r', uid, message.chat.id, await state.get_state(), (message.text or '')[:120])
        await state.clear(); await delete_input(message); return
    action=ctx.get('action'); payload=ctx.get('payload') or {}; kind=ctx.get('input_kind')
    if action in features.CFG_ACTIONS: return await features.handle_cfg_input(message,state,ctx)
    log.info('Admin input received: user_id=%s action=%s field=%s kind=%s text=%r', uid, action, ctx.get('field'), kind, (message.text or '')[:120])
    # Authorization is checked before parsing or mutating anything.
    admin_actions={'question_add_key','question_add_text','question_add_display','question_edit_text','question_edit_display','question_add_choices','question_edit_choices','text_edit','text_format','admin_add','admin_remove','blacklist_add_user','blacklist_add_reason','blacklist_search','template_add','invite_chat','application_search','decline_reason'}
    if action in admin_actions and not auth.is_admin(uid):
        await state.clear(); await delete_input(message); return await denied(message.bot,message.chat.id,uid,state)
    if action in {'question_add_key','question_add_text','question_add_display','question_edit_text','question_edit_display','question_add_choices','question_edit_choices','text_edit','text_format','admin_add','admin_remove','blacklist_add_user','blacklist_add_reason','blacklist_search','template_add','invite_chat','application_search','decline_reason'} and not auth.is_main_admin(uid) and action not in {'application_search','decline_reason'}:
        await state.clear(); await delete_input(message); return await denied(message.bot,message.chat.id,uid,state)
    if action=='application_answer' and auth.is_admin(uid):
        await state.clear(); await delete_input(message); return await denied(message.bot,message.chat.id,uid,state)
    if action=='application_answer':
        current_app=app_row(uid)
        if not current_app or current_app['state'] not in ('created','canceled'):
            await state.clear(); await delete_input(message); return
        index=int(payload.get('index',data.get('app_index',0))); qs=question_rows()
        if not 0 <= index < len(qs):
            await delete_input(message); return await show_app_question(message.bot,message.chat.id,uid,state)
        q=qs[index]; ok,val,error=validate_answer((q['question_type'] or 'text').strip().lower(),message.text or '',q['choices'])
        log.info('validate %s: %s (%s)',q['question_key'],ok,error)
    else:
        ok,val,error=valid_input(kind,message.text or '')
    if not ok:
        await delete_input(message)
        if action=='application_answer':
            await safe_edit(message.bot,message.chat.id,uid,f'<b>Некорректный ответ</b>\n{esc(error)}\n\n{esc(q["question_text"])}',kb([[('← Назад','app:back')]]),state)
        else:
            await safe_edit(message.bot,message.chat.id,uid,f'<b>Некорректный ввод</b>\n{esc(error)}\n\nВведите значение ещё раз.',kb([[('← Назад','nav:back')]]),state)
        return
    nav_data=await state.get_data(); nav_stack=list(nav_data.get('navigation_stack') or [])
    if nav_stack and nav_stack[-1].get('screen')=='input':
        nav_stack.pop(); await state.update_data(navigation_stack=nav_stack,last_screen=nav_stack[-1].get('screen') if nav_stack else None)
    try:
        if action=='application_answer':
            d=await state.get_data(); qs=question_rows(); index=int(payload.get('index',d.get('app_index',0)))
            if not 0 <= index < len(qs):
                await delete_input(message); await state.update_data(input_context=None)
                return await show_app_question(message.bot,message.chat.id,uid,state)
            field=qs[index]['question_key']; answers=d.get('app_answers',{}) or {}; answers[field]=val
            await state.update_data(app_answers=answers,app_index=index+1,input_context=None)
            await state.set_state(None); await delete_input(message)
            await show_app_question(message.bot,message.chat.id,uid,state); return
        if action=='question_add_key':
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,39}',str(val)): raise ValueError('Ключ должен начинаться с латинской буквы и содержать только латиницу, цифры и _.')
            if execute('SELECT 1 FROM questions WHERE question_key=?',(val,),one=True): raise ValueError('Такой ключ уже существует.')
            await state.update_data(draft_question={'key':val,'type':'text','choices':None}); await state.set_state(None); await delete_input(message)
            return await safe_edit(message.bot,message.chat.id,uid,'<b>Тип вопроса:</b>',kb([[('Текст','q:type:text'),('Число','q:type:number')],[('Ник Minecraft','q:type:nick'),('Выбор из вариантов','q:type:choice')],[('← Назад','nav:back')]]),state)
        if action=='question_add_text':
            d=await state.get_data(); draft=d.get('draft_question',{}); draft['text']=val; await state.update_data(draft_question=draft)
            await set_input(state,'question_add_display','display_text','text','questions',{})
            await delete_input(message); return await safe_edit(message.bot,message.chat.id,uid,'Введите шаблон отображения. Используйте {answer}:',kb([[('← Назад','nav:back')]]),state)
        if action=='question_add_display':
            d=await state.get_data(); draft=d.get('draft_question',{}); draft['display']=val
            await state.update_data(draft_question=draft); await delete_input(message)
            if draft.get('type')=='choice':
                await set_input(state,'question_add_choices','choices','text','questions',{})
                return await safe_edit(message.bot,message.chat.id,uid,'Введите варианты ответа (по одному в строке, минимум 2):',kb([[('← Назад','nav:back')]]),state)
            execute('INSERT INTO questions(question_key,question_text,display_text,order_num,question_type,choices) VALUES(?,?,?,COALESCE((SELECT MAX(order_num)+1 FROM questions),1),?,NULL)',(draft['key'],draft['text'],val,draft.get('type','text')))
            log_admin_action(uid,'добавил вопрос',None,draft['key'])
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); await navigation.back(state); return await show_questions_menu(message.bot,message.chat.id,uid,state)
        if action=='question_add_choices':
            choices=[x.strip() for x in (message.text or '').split('\n') if x.strip()]
            if len(choices)<2: raise ValueError('Нужно указать минимум два варианта, каждый с новой строки.')
            if len(choices)>50 or any(len(x)>64 for x in choices): raise ValueError('Максимум 50 вариантов, длина каждого — до 64 символов.')
            d=await state.get_data(); draft=d.get('draft_question',{})
            draft['choices']=choices; await state.update_data(draft_question=draft)
            preview='\n'.join(esc(x) for x in choices)
            await state.set_state(None); await delete_input(message)
            return await safe_edit(message.bot,message.chat.id,uid,f'<b>Предпросмотр вариантов</b>\n{preview}',kb([[('Сохранить','q:saveadd'),('← Назад','q:editchoices')]]),state)
        if action=='question_edit_choices':
            choices=[x.strip() for x in (message.text or '').split('\n') if x.strip()]
            if len(choices)<2: raise ValueError('Нужно указать минимум два варианта.')
            if len(choices)>50 or any(len(x)>64 for x in choices): raise ValueError('Максимум 50 вариантов, длина каждого — до 64 символов.')
            key=payload['key']; execute("UPDATE questions SET question_type='choice',choices=? WHERE question_key=?",(json.dumps(choices,ensure_ascii=False),key))
            log_admin_action(uid,'изменил варианты вопроса',None,key)
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); await navigation.back(state); return await show_question_item(message.bot,message.chat.id,uid,state,key)
        if action in ('question_edit_text','question_edit_display'):
            key=payload['key']; col='question_text' if action=='question_edit_text' else 'display_text'
            if not execute(f'UPDATE questions SET {col}=? WHERE question_key=?',(val,key)): raise ValueError('Вопрос не найден.')
            log_admin_action(uid,'изменил вопрос' if col=='question_text' else 'изменил отображение вопроса',None,key)
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); return await show_question_item(message.bot,message.chat.id,uid,state,key)
        if action=='text_edit':
            execute('UPDATE texts SET text_content=? WHERE text_key=?',(val,payload['key']))
            log_admin_action(uid,'изменил текст бота',None,payload['key'])
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); await push_screen(state,'text_item',{'key':payload['key']}); return await show_text_item(message.bot,message.chat.id,uid,state,payload['key'])
        if action=='text_format':
            if val not in ('HTML','Markdown','MarkdownV2'): raise ValueError('Допустимые форматы: HTML, Markdown, MarkdownV2.')
            execute('UPDATE texts SET parse_mode=? WHERE text_key=?',(val,payload['key']))
            log_admin_action(uid,'изменил формат текста',None,f'{payload["key"]}: {val}')
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); await push_screen(state,'text_item',{'key':payload['key']}); return await show_text_item(message.bot,message.chat.id,uid,state,payload['key'])
        if action=='admin_add':
            try: chat=await message.bot.get_chat(val); tag=chat.username
            except Exception: tag=None
            if not auth.add_admin(val,tag): raise ValueError('Администратор уже существует или не добавлен.')
            log_admin_action(uid,'добавил администратора',int(val))
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); return await show_admins(message.bot,message.chat.id,uid,state)
        if action=='admin_remove':
            if not auth.remove_admin(val): raise ValueError('Администратор не найден или является главным администратором.')
            log_admin_action(uid,'удалил администратора',int(val))
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); return await show_admins(message.bot,message.chat.id,uid,state)
        if action=='blacklist_add_user':
            if isinstance(val,str) and val.startswith('@'):
                tag=val[1:]; found=execute('SELECT user,tag FROM applications WHERE tag=?',(tag,),one=True)
                if not found: raise ValueError('Пользователь с таким username не найден в заявках. Используйте числовой ID.')
                target=found['user']; tag=found['tag']
            else:
                target=int(val); found=execute('SELECT tag FROM applications WHERE user=?',(target,),one=True); tag=found['tag'] if found else None
            if execute('SELECT 1 FROM blacklist WHERE user_id=?',(target,),one=True): raise ValueError('Пользователь уже в чёрном списке.')
            await state.update_data(blacklist_target=target,blacklist_tag=tag)
            await set_input(state,'blacklist_add_reason','reason','text','blacklist',{})
            await delete_input(message); return await safe_edit(message.bot,message.chat.id,uid,f'Укажите причину для {user_mention(target)}:',kb([[('← Назад','nav:back')]]),state)
        if action=='blacklist_add_reason':
            d=await state.get_data(); target=d['blacklist_target']; tag=d.get('blacklist_tag')
            execute('INSERT INTO blacklist(user_id,tag,reason,added_by) VALUES(?,?,?,?)',(target,tag,val,uid))
            log_admin_action(uid,'добавил в чёрный список',target,val)
            execute("UPDATE applications SET state='canceled',comment=? WHERE user=? AND state='sended'",('Чёрный список: '+val,target))
            await refresh_admin_pending_notice(message.bot)
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); return await show_blacklist(message.bot,message.chat.id,uid,state)
        if action=='blacklist_search':
            term=val
            if str(term).isdigit(): found=execute('SELECT user_id,tag,reason FROM blacklist WHERE user_id=?',(int(term),),one=True)
            else: found=execute("SELECT user_id,tag,reason FROM blacklist WHERE tag LIKE ? ESCAPE '\\'",('%'+term.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%',),one=True)
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message)
            if not found: return await safe_edit(message.bot,message.chat.id,uid,'Ничего не найдено.',kb([[('← Назад','bl:page:0')]]),state)
            return await show_blacklist_item(message.bot,message.chat.id,uid,state,found['user_id'])
        if action=='template_add':
            execute('INSERT INTO decline_templates(template_text,added_by) VALUES(?,?)',(val,uid))
            log_admin_action(uid,'добавил шаблон отказа',None,val)
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); return await show_templates(message.bot,message.chat.id,uid,state)
        if action=='invite_chat':
            me=await message.bot.get_me(); member=await message.bot.get_chat_member(val,me.id)
            if member.status not in ('administrator','creator'): raise ValueError('Бот должен быть администратором указанного чата.')
            execute('UPDATE invite_settings SET chat_id=?,updated_by=?',(str(val),uid))
            log_admin_action(uid,'изменил чат приглашений',None,str(val))
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); return await show_invites(message.bot,message.chat.id,uid,state)
        if action=='application_search':
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); await push_screen(state,'search_results',{'page':0}); return await show_search_results(message.bot,message.chat.id,uid,state,str(val),0)
        if action=='decline_reason':
            await state.set_state(None); await state.update_data(input_context=None); await delete_input(message); return await finish_decline(message.bot,message.chat.id,uid,state,int(payload['target']),str(val),bool(payload.get('final')))
    except Exception as e:
        log.exception('input action failed: %s',action)
        await delete_input(message)
        await safe_edit(message.bot,message.chat.id,uid,f'<b>Не удалось выполнить действие</b>\n{esc(e)}\n\nПопробуйте ещё раз.',kb([[('← Назад','nav:back')]]),state)

# ---------- item and list screens ----------
async def show_question_item(bot,chat,uid,state,key):
    r=execute('SELECT * FROM questions WHERE question_key=?',(key,),one=True)
    if not r: return await show_questions_menu(bot,chat,uid,state)
    rows=[[('Изменить вопрос','q:edittext:'+key),('Изменить вывод','q:editdisplay:'+key)],[('Тип вопроса','q:edittype:'+key)],[('Удалить','q:delete:'+key)]]+nav()
    typ=(r['question_type'] or 'text').strip().lower(); choices=r['choices'] or '[]'
    await safe_edit(bot,chat,uid,f'<b>{esc(r["question_key"])}</b>\nТип: {esc(typ)}\nВарианты: {esc(choices)}\n\nВопрос: {esc(r["question_text"])}\n\nОтображение: {esc(r["display_text"])}',kb(rows),state)
async def show_text_item(bot,chat,uid,state,key):
    r=execute('SELECT text_key,text_content,parse_mode,description FROM texts WHERE text_key=?',(key,),one=True)
    if not r: return await show_texts_menu(bot,chat,uid,state)
    rows=[[('Изменить текст','txt:edit:'+key),('Формат','txt:editformat:'+key)]]+nav('txt:list:0')
    await safe_edit(bot,chat,uid,f'<b>{esc(r["description"] or key)}</b>\nКлюч: <code>{esc(key)}</code>\nФормат: {esc(r["parse_mode"])}\n\n{esc(r["text_content"][:2500])}',kb(rows),state)
async def show_admin_item(bot,chat,uid,state,target):
    info=execute('SELECT * FROM admins WHERE user_id=?',(target,),one=True)
    if not info: return await show_admins(bot,chat,uid,state)
    label=info['display_name'] or (('@'+info['tag']) if info['tag'] else str(target))
    details=''
    if auth.is_main_admin(target):
        text=f'<b>Главный администратор</b>\n{user_mention(target,label)}\nID: <code>{target}</code>{details}\n\nГлавных администраторов нельзя удалить.'
        rows=nav()
    else:
        text=f'<b>Администратор</b>\n{user_mention(target,label)}\nID: <code>{target}</code>{details}'
        rows=[[('Удалить','adm:removeconfirm:'+str(target))]]+nav()
    return await safe_edit(bot,chat,uid,text,kb(rows),state)

async def show_blacklist_item(bot,chat,uid,state,target):
    r=execute('SELECT user_id,tag,reason,added_by,added_at FROM blacklist WHERE user_id=?',(target,),one=True)
    if not r: return await show_blacklist(bot,chat,uid,state)
    await safe_edit(bot,chat,uid,f'<b>Пользователь в чёрном списке</b>\n{user_mention(target)}\nID: <code>{target}</code>\nПричина: {esc(r["reason"])}\nДобавил: {r["added_by"]}\nДата: {esc(r["added_at"])}',kb([[('Удалить из списка','bl:delete:'+str(target))]]+nav('bl:list:0')),state)
async def show_template_item(bot,chat,uid,state,tid):
    r=execute('SELECT id,template_text FROM decline_templates WHERE id=?',(tid,),one=True)
    if not r: return await show_templates(bot,chat,uid,state)
    await safe_edit(bot,chat,uid,f'<b>Шаблон #{tid}</b>\n\n{esc(r["template_text"])}',kb([[('Удалить','tpl:delete:'+str(tid))]]+nav('tpl:list:0')),state)
async def show_search_results(bot,chat,uid,state,query,page=0):
    q=query.strip(); safe=q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
    if q.isdigit(): items=execute('SELECT id,user,tag,state,reviewed_by,reviewed_at FROM applications WHERE user=? OR id=? ORDER BY id DESC',(int(q),int(q)),all=True) or []
    elif q.startswith('@'): items=execute('SELECT id,user,tag,state,reviewed_by,reviewed_at FROM applications WHERE tag=? ORDER BY id DESC',(q[1:],),all=True) or []
    else: items=execute("SELECT id,user,tag,state,reviewed_by,reviewed_at FROM applications WHERE tag LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT 50",('%'+safe+'%',),all=True) or []
    size=7; pages=max(1,(len(items)+size-1)//size); page=max(0,min(int(page),pages-1))
    await state.update_data(search_query=q,search_page=page)
    visible=items[page*size:(page+1)*size]
    rows=[]
    for r in visible:
        reviewer,reviewed_at=reviewer_for_application(r)
        label=f'{person_name(r["user"])} ({r["user"]})'
        rows.append([(label[:60],f'app:open:{r["user"]}')])
    pg=pager(page,len(items),size,'appsearch')
    if pg: rows.append(pg)
    rows+=nav()
    await safe_edit(bot,chat,uid,f'<b>Результаты поиска</b>\nЗапрос: {esc(q)}\nНайдено: {len(items)}',kb(rows),state)
async def show_application_card(bot,chat,uid,state,target):
    r=app_row(target)
    if r and r['state']=='sended':
        ok,owner=lock_app(target,uid)
        if not ok:
            return await safe_edit(bot,chat,uid,f'Заявка сейчас рассматривается администратором <code>{owner}</code>. Она автоматически освободится по тайм-ауту.',kb(nav('app:search')),state)
        r=app_row(target)
    if not r: return await safe_edit(bot,chat,uid,'Заявка не найдена.',kb(nav('app:review:0')),state)
    answers=json.loads(r['answers'] or '{}')
    if r['state']=='sended': await state.update_data(current_review_uid=target)
    qs=questions(); lines=[f'<b>Заявка</b>',f'Пользователь: {user_mention(target)} (<code>{target}</code>)',f'Статус: {esc(r["state"])}']
    reviewer,reviewed_at=reviewer_for_application(r)
    if reviewer:
        lines.append(f'Рассмотрел: {user_mention(reviewer,admin_label(reviewer))}')
        if reviewed_at: lines.append(f'Дата решения: {esc(reviewed_at)}')
    for key,q,display in qs:
        lines.append(format_display_html(display, answers.get(key,'Не заполнено'))) 
    lock=r['locked_by']; rows=[]
    if lock and lock!=uid: lines.append(f'\n[!] Заблокировано администратором <code>{lock}</code>')
    elif r['state']=='sended': rows=[[('Одобрить','app:approve:'+str(target)),('Отклонить','app:decline:'+str(target))],[('Пропустить','app:skipreview')]]
    elif r['state']=='applied': rows=[[('Повторно отправить ссылку','app:resend:'+str(target))]]
    elif r['state']=='canceled' and not execute('SELECT 1 FROM blacklist WHERE user_id=?',(target,),one=True): rows=[[('Дать ещё одну попытку','app:retry:'+str(target))]]
    markup=kb_with_profile(rows+nav('app:search'), target)
    await safe_edit(bot,chat,uid,'\n\n'.join(lines),markup,state)
async def review_next(bot,chat,uid,state):
    d=await state.get_data(); previous=d.get('current_review_uid')
    r=execute("SELECT user FROM applications WHERE state='sended' AND user<>COALESCE(?, -1) ORDER BY created_at,id LIMIT 1",(previous,),one=True)
    if not r: return await safe_edit(bot,chat,uid,'[ok] Заявок на рассмотрении нет.',kb(nav()),state)
    target=r['user']; ok,owner=lock_app(target,uid)
    if not ok: return await safe_edit(bot,chat,uid,f'[!] Заявка занята администратором <code>{owner}</code>.',kb([[('Следующая','app:review:0')]]+nav()),state)
    await push_screen(state,'application_card',{'target':target})
    await show_application_card(bot,chat,uid,state,target)
async def finish_decline(bot,chat,uid,state,target,reason,final=False):
    r=app_row(target)
    if not r or r['state']!='sended': return await safe_edit(bot,chat,uid,'Заявка уже обработана или не найдена.',kb(nav()),state)
    if r['locked_by'] not in (None,uid): return await safe_edit(bot,chat,uid,'[!] Заявку удерживает другой администратор.',kb(nav()),state)
    history_status='canceled_final' if final else 'canceled'
    current_state='canceled_final' if final else 'created'
    with transaction(immediate=True) as c:
        cur=c.execute("UPDATE applications SET state=?,comment=?,answers=CASE WHEN ?='created' THEN '{}' ELSE answers END,reviewed_by=?,reviewed_at=?,locked_by=NULL,locked_at=NULL WHERE user=? AND state='sended' AND (locked_by IS NULL OR locked_by=?)",(current_state,reason,current_state,uid,datetime.now(timezone.utc).isoformat(),target,uid))
        if cur.rowcount!=1: raise ValueError('Заявка уже была обработана.')
    save_history(target,r['tag'],history_status,reason,r['answers'],uid)
    log_admin_action(uid,'окончательно отклонил заявку' if final else 'отклонил заявку и автоматически открыл повторную подачу',target,reason)
    await refresh_admin_pending_notice(bot)
    await navigation.back(state)
    await navigation.back(state)
    notice=('Окончательный отказ: ' if final else 'Заявка отклонена. Повторная подача уже доступна; заполните анкету заново. Причина: ')+esc(reason)
    try: await bot.send_message(target,strip_emoji(notice),parse_mode=ParseMode.HTML)
    except Exception: pass
    if not final: await send_fresh_menu(bot,target)
    await review_next(bot,chat,uid,state)

async def send_fresh_menu(bot:Bot,uid:int):
    """Replace a user's (possibly stale) menu with a new one, e.g. after the admin allows a retry."""
    try:
        row=get_session(uid,uid); old=row['anchor_message_id'] if row else None
        text,markup=await screens.build_main_menu(bot,uid,uid,None,{})
        sent=await bot.send_message(uid,text,reply_markup=markup,parse_mode=ParseMode.HTML,disable_web_page_preview=True)
        set_anchor(uid,uid,sent.message_id)
        if old:
            try: await bot.delete_message(uid,old)
            except Exception: pass
    except Exception: log.exception('could not refresh menu for %s',uid)

async def user_invite_link(bot:Bot,uid:int,regenerate:bool=False)->str|None:
    """Invite link for an approved user, always for the *current* invite chat.
    A stored link is reused only if it was generated for the chat that is configured now."""
    row=app_row(uid); s=invites.settings(); current=str(s['chat_id']) if s.get('chat_id') else None
    link=row['invite_link'] if row else None
    stored_chat=row['invite_chat_id'] if row and 'invite_chat_id' in row.keys() else None
    if link and not regenerate and current and stored_chat is not None and str(stored_chat)==current:
        return link
    new=await invites.generate(bot,uid,remember=True)
    if new:
        execute('UPDATE applications SET invite_link=?,invite_chat_id=? WHERE user=?',(new,current,uid))
        return new
    # Generation failed: keep an old link only when it cannot belong to a different chat.
    if link and not regenerate and (stored_chat is None or str(stored_chat)==current): return link
    return None

async def approve_application(bot:Bot,target:int,admin_id:int)->tuple[bool,str|None]:
    """Persist approval first; RCON failures never roll back the application decision."""
    if not auth.is_admin(admin_id): raise PermissionError('Недостаточно прав')
    if execute('SELECT 1 FROM blacklist WHERE user_id=?',(target,),one=True):
        return False, 'Пользователь находится в чёрном списке. Сначала снимите ограничение.'
    row=app_row(target)
    if not row or row['state']!='sended' or row['locked_by'] not in (None,admin_id):
        return False, 'Заявка уже обработана или занята.'
    with transaction(immediate=True) as c:
        cur=c.execute("UPDATE applications SET state='applied',reviewed_by=?,reviewed_at=?,locked_by=NULL,locked_at=NULL,join_notice_status='pending',join_notice_at=NULL WHERE user=? AND state='sended' AND (locked_by IS NULL OR locked_by=?)",(admin_id,datetime.now(timezone.utc).isoformat(),target,admin_id))
        if cur.rowcount!=1: raise ValueError('Заявка уже обработана.')
    save_history(target,row['tag'],'applied',None,row['answers'],admin_id)
    log_admin_action(admin_id,'одобрил заявку',target)
    rcon_msg=None; nick=None
    setting=rcon.get_rcon_settings()
    if setting['is_enabled']:
        answers=get_answers(target)
        nick=answers.get('nick')
        if not nick:
            rcon_msg='Ник не указан - вайтлист не обновлён'
        else:
            try:
                ok,msg=await rcon.add_to_whitelist(str(nick))
            except Exception as exc:
                ok=False; msg=str(exc)
                log.exception('RCON approval failed: user_id=%s nick=%s',target,nick)
            rcon_msg=msg if ok else f'Ошибка RCON: {msg}'
            log.info('RCON approval: user_id=%s nick=%s result=%s',target,nick,ok)
        if rcon_msg and rcon_msg.startswith('Уже в вайтлисте'):
            rcon_msg='Уже в вайтлисте'
        elif rcon_msg and not rcon_msg.startswith('Ошибка') and rcon_msg!='Ник не указан - вайтлист не обновлён':
            rcon_msg='Добавлен в вайтлист'
    link=await user_invite_link(bot,target,regenerate=True)
    if link:
        try: await bot.send_message(target,strip_emoji(f'Ваша заявка одобрена. Ссылка для вступления: {esc(link)}'),parse_mode=ParseMode.HTML)
        except Exception: pass
    else:
        try: await bot.send_message(target,'Ваша заявка одобрена. Администрация сообщит ссылку отдельно.')
        except Exception: pass
    await send_approved_to_group(bot,target,admin_id)
    await maybe_send_join_topic_notice(bot,target)
    await refresh_admin_pending_notice(bot)
    return True,rcon_msg

async def send_approved_to_group(bot:Bot,target:int,admin_id:int):
    if not APPROVED_GROUP_ID: return
    r=app_row(target)
    if not r: return
    answers=json.loads(r['answers'] or '{}')
    lines=[f'Пользователь: {user_mention(target)}',f'ID: <code>{target}</code>',f'Одобрил: {user_mention(admin_id,admin_label(admin_id))}',f'Время: {datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")}']
    for key,_,display in questions(): lines.append(format_display_html(display, answers.get(key,'Не заполнено'))) 
    try: await bot.send_message(APPROVED_GROUP_ID,strip_emoji('\n\n'.join(lines)),message_thread_id=APPROVED_TOPIC_ID or None,parse_mode=ParseMode.HTML,disable_notification=True)
    except Exception: log.exception('approved group notification failed')


def _chat_member_is_present(member)->bool:
    status=getattr(member,'status',None)
    if status in ('member','administrator','creator'):
        return True
    return status=='restricted' and bool(getattr(member,'is_member',False))

async def maybe_send_join_topic_notice(bot:Bot,target:int)->bool:
    """Send one nick/profile notice only after approval and confirmed group membership."""
    settings=invites.settings()
    if not settings.get('join_topic_enabled') or not settings.get('join_topic_id') or not settings.get('chat_id'):
        return False
    if not execute("SELECT 1 FROM questions WHERE question_key='nick' LIMIT 1",one=True):
        execute('UPDATE invite_settings SET join_topic_enabled=0')
        log.warning('Join-topic notice disabled: application question nick is missing')
        return False
    row=execute('SELECT state,answers,join_notice_status,join_notice_at FROM applications WHERE user=?',(target,),one=True)
    if not row or row['state']!='applied':
        log.debug('Join-topic notice skipped: user_id=%s application_state=%s',target,row['state'] if row else None)
        return False
    try:
        answers=json.loads(row['answers'] or '{}')
    except (TypeError,ValueError):
        log.exception('Cannot decode application answers for join notice: user_id=%s',target)
        return False
    nick=str(answers.get('nick') or '').strip()
    if not nick:
        log.info('Join-topic notice skipped: approved application has no nick answer; user_id=%s',target)
        return False
    chat_id=int(settings['chat_id'])
    try:
        member=await bot.get_chat_member(chat_id=chat_id,user_id=target)
        if not _chat_member_is_present(member):
            log.debug('Join-topic notice waiting for actual membership: user_id=%s status=%s',target,getattr(member,'status',None))
            return False
    except Exception:
        log.exception('Could not confirm membership before join-topic notice: user_id=%s chat_id=%s',target,chat_id)
        return False

    # Atomic reservation prevents duplicate messages if approval and chat_member updates race.
    with transaction(immediate=True) as c:
        current=c.execute('SELECT state,join_notice_status,join_notice_at FROM applications WHERE user=?',(target,)).fetchone()
        if not current or current['state']!='applied' or current['join_notice_status']=='sent':
            return False
        if current['join_notice_status']=='sending' and current['join_notice_at']:
            try:
                stamp=datetime.fromisoformat(str(current['join_notice_at']).replace('Z','+00:00'))
                if (datetime.now(timezone.utc)-stamp).total_seconds()<300:
                    return False
            except Exception:
                pass
        c.execute("UPDATE applications SET join_notice_status='sending',join_notice_at=? WHERE user=? AND state='applied'",(datetime.now(timezone.utc).isoformat(),target))
    try:
        name=user_mention(target)
        text=f'{name}\nНик: <code>{esc(nick)}</code>'
        sent=await bot.send_message(chat_id=chat_id,text=text,message_thread_id=int(settings['join_topic_id']),parse_mode=ParseMode.HTML,disable_web_page_preview=True)
        execute("UPDATE applications SET join_notice_status='sent',join_notice_at=CURRENT_TIMESTAMP WHERE user=? AND state='applied'",(target,))
        try: settings_store.track_nick_notice(chat_id,sent.message_id,int(settings['join_topic_id']),target,text)
        except Exception: log.exception('could not track nick notice: message_id=%s',sent.message_id)
        log.info('Join-topic notice sent: user_id=%s chat_id=%s topic_id=%s message_id=%s',target,chat_id,settings['join_topic_id'],sent.message_id)
        return True
    except Exception:
        execute("UPDATE applications SET join_notice_status='pending',join_notice_at=NULL WHERE user=? AND state='applied' AND join_notice_status='sending'",(target,))
        log.exception('Join-topic notice failed: user_id=%s chat_id=%s topic_id=%s',target,chat_id,settings['join_topic_id'])
        return False


async def admin_recipients()->list[int]:
    rows=execute('SELECT user_id FROM admins',all=True) or []
    return sorted({int(r['user_id']) for r in rows}|set(MAIN_ADMINS))

def pending_application_count()->int:
    row=execute("SELECT COUNT(*) n FROM applications WHERE state='sended'",one=True)
    return int(row['n'] if row else 0)

def pending_word(count:int)->str:
    n=abs(count)%100
    if 11<=n<=14: noun='новых заявок'
    else:
        last=n%10
        noun='новая заявка' if last==1 else ('новые заявки' if 2<=last<=4 else 'новых заявок')
    return f'{count} {noun}'

async def refresh_admin_pending_notice(bot:Bot, admin_id:int|None=None, latest_target:int|None=None):
    """Keep one separate, editable pending-count message per administrator."""
    count=pending_application_count()
    if latest_target is None and count:
        latest_row=execute("SELECT user FROM applications WHERE state='sended' ORDER BY created_at DESC,id DESC LIMIT 1",one=True)
        latest_target=int(latest_row['user']) if latest_row else None
    recipients=[admin_id] if admin_id is not None else await admin_recipients()
    for recipient in recipients:
        row=execute('SELECT message_id FROM admin_pending_notices WHERE admin_id=?',(recipient,),one=True)
        message_id=int(row['message_id']) if row and row['message_id'] else None
        if count<=0:
            if message_id:
                try: await bot.delete_message(recipient,message_id)
                except TelegramBadRequest: pass
                except Exception: log.exception('Could not remove pending notice for admin %s',recipient)
            execute('INSERT INTO admin_pending_notices(admin_id,message_id) VALUES(?,NULL) ON CONFLICT(admin_id) DO UPDATE SET message_id=NULL,updated_at=CURRENT_TIMESTAMP',(recipient,))
            continue
        text=pending_word(count)
        if settings_store.miniapp_active():
            from aiogram.types import WebAppInfo
            markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Открыть заявки',web_app=WebAppInfo(url=settings_store.miniapp_url()))]])
        else:
            markup=kb([[('Открыть заявки','app:review:0')]])
        if latest_target:
            markup.inline_keyboard.append([profile_button(latest_target)])
        if message_id:
            try:
                await bot.edit_message_text(chat_id=recipient,message_id=message_id,text=text,reply_markup=markup,disable_web_page_preview=True)
                continue
            except TelegramBadRequest as exc:
                if 'message is not modified' in str(exc).lower():
                    continue
                log.warning('Pending notice edit failed for admin %s: %s',recipient,exc)
            except TelegramForbiddenError:
                log.warning('Pending notice unavailable for admin %s',recipient)
                continue
            except Exception:
                log.exception('Pending notice edit failed for admin %s',recipient)
        try:
            sent=await bot.send_message(recipient,text,reply_markup=markup,disable_web_page_preview=True)
            execute('INSERT INTO admin_pending_notices(admin_id,message_id) VALUES(?,?) ON CONFLICT(admin_id) DO UPDATE SET message_id=excluded.message_id,updated_at=CURRENT_TIMESTAMP',(recipient,sent.message_id))
        except TelegramForbiddenError:
            log.warning('Pending notice not delivered: admin %s has not started the bot or blocked it',recipient)
        except Exception:
            log.exception('Pending notice send failed for admin %s',recipient)
        await asyncio.sleep(0.04)

async def notify_new_application(bot:Bot,target:int):
    """Refresh the single pending-count message instead of sending per-application messages."""
    if app_row(target):
        await refresh_admin_pending_notice(bot, latest_target=target)


# ---------- callbacks: one dispatcher with namespace routing ----------
@router.callback_query()
async def callback_router(call:CallbackQuery,state:FSMContext):
    await call.answer()
    uid=call.from_user.id; chat=call.message.chat.id; bot=call.bot; raw=call.data or ''; p=raw.split(':'); ns=p[0] if p else ''
    if chat!=uid: return
    touch_user(call.from_user)
    # Mini App mode: regular users only get the single «Открыть» menu; admins keep the bot panel.
    if settings_store.miniapp_active() and not auth.is_admin(uid) and ns!='noop':
        return await home(bot,chat,uid,state)
    await remove_legacy_keyboard(bot,chat,uid)
    # Legacy cancel callbacks are translated into the one stack-based Back action.
    if ns=='input' and len(p)>1 and p[1]=='cancel': ns='nav'; p=['nav','back']
    if ns=='nav' and len(p)>1 and p[1]=='back':
        if await state.get_state() == Form.waiting_for_input:
            await state.set_state(None); await state.update_data(input_context=None)
        d=await back_screen(state); scr=d.get('screen')
        if scr=='question_type_edit':
            key=d.get('payload',{}).get('key','')
            return await safe_edit(bot,chat,uid,'<b>Тип вопроса:</b>',kb([[('Текст','q:settype:'+key+':text'),('Число','q:settype:'+key+':number')],[('Ник Minecraft','q:settype:'+key+':nick'),('Выбор из вариантов','q:settype:'+key+':choice')],[('← Назад','nav:back')]]),state)
        if scr=='question_add':
            draft=(await state.get_data()).get('draft_question') or {}
            if draft.get('key'):
                return await safe_edit(bot,chat,uid,'<b>Тип вопроса:</b>',kb([[('Текст','q:type:text'),('Число','q:type:number')],[('Ник Minecraft','q:type:nick'),('Выбор из вариантов','q:type:choice')],[('← Назад','nav:back')]]),state)
            return await safe_edit(bot,chat,uid,'Добавление вопроса отменено. Нажмите продолжить, чтобы ввести ключ.',kb([[('Продолжить','q:resumeadd')],[('← Назад','nav:back')]]),state)
        return await render_screen(scr,d.get('payload',{}),bot,chat,uid,state)
    if ns=='noop': return
    if ns=='menu':
        if p[1]=='home': return await home(bot,chat,uid,state)
        if p[1]=='server':
            await push_screen(state,'server_info',{})
            return await features.show_server(bot,chat,uid,state)
        if p[1]=='closed': return await safe_edit(bot,chat,uid,esc(get_text('applications_closed_text')),kb(nav()),state)
        if p[1]=='status':
            r=app_row(uid); status=r['state'] if r else 'created'; reason=r['comment'] if r else None
            blocked=bool(execute('SELECT 1 FROM blacklist WHERE user_id=?',(uid,),one=True))
            label='Подача заявки недоступна. Пользователь находится в чёрном списке.' if blocked else {'created':'Заявка не отправлена','sended':'Заявка рассматривается','applied':'Заявка одобрена','canceled':'Заявка отклонена. Можно обратиться к администрации.','canceled_final':'Получен окончательный отказ.'}.get(status,status)
            details=[f'<b>Информация о заявке</b>',esc(label)]
            if r:
                reviewer,reviewed_at=reviewer_for_application(r)
                if reviewer:
                    details.append(f'Рассмотрел: {user_mention(reviewer,admin_label(reviewer))}')
                    if reviewed_at: details.append(f'Дата решения: {esc(reviewed_at)}')
            if reason: details.append(esc(reason))
            return await safe_edit(bot,chat,uid,'\n'.join(details),kb_with_profile(nav(), uid),state)
    if ns=='appsearch':
        if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
        d=await state.get_data(); page=int(p[2]); await navigation.replace_current(state,'search_results',{'page':page}); return await show_search_results(bot,chat,uid,state,d.get('search_query',''),page)
    if ns=='app':
        action=p[1]
        if action in ('resume','ans','back','cancel','submit','restart','start') and auth.is_admin(uid): return await denied(bot,chat,uid,state)
        if action=='start':
            if await user_is_chat_member(bot,uid,state):
                return await show_already_member(bot,chat,uid,state)
            if execute('SELECT 1 FROM blacklist WHERE user_id=?',(uid,),one=True):
                return await safe_edit(bot,chat,uid,'Подача заявки недоступна. Обратитесь к администрации.',kb(nav()),state)
            setting=execute('SELECT is_open FROM applications_settings LIMIT 1',one=True)
            if setting and not setting['is_open']:
                return await safe_edit(bot,chat,uid,esc(get_text('applications_closed_text')),kb(nav()),state)
            current=app_row(uid)
            if current and current['state'] in ('sended','applied','canceled_final'):
                return await safe_edit(bot,chat,uid,'Заявка уже отправлена или обработана. Откройте информацию о заявке.',kb([[('Информация о заявке','menu:status')],[('← Назад','nav:back')]]),state)
            if not current:
                execute("INSERT OR IGNORE INTO applications(user,tag,state,answers) VALUES(?,?,'created','{}')",(uid,call.from_user.username))
                current=app_row(uid)
            qs=question_rows()
            if not qs:
                return await safe_edit(bot,chat,uid,'Анкета пока не настроена. Попробуйте позже.',kb(nav()),state)
            try: saved=json.loads(current['answers'] or '{}') if current and current['state']!='canceled' else {}
            except (TypeError,ValueError): saved={}
            await state.update_data(app_index=0,app_answers=saved,is_admin=False)
            await state.set_state(None); await state.update_data(input_context=None)
            await push_screen(state,'application_question',{'index':0})
            return await show_app_question(bot,chat,uid,state)
        if action=='resume': return await show_app_question(bot,chat,uid,state)
        if action=='ans':
            # This callback is scoped to the private chat owner (chat == uid).
            if execute('SELECT 1 FROM blacklist WHERE user_id=?',(uid,),one=True): return await safe_edit(bot,chat,uid,'Подача заявки недоступна. Обратитесь к администрации.',kb(nav()),state)
            if len(p)!=4: return
            key=p[2]
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,39}',key) or not p[3].isdigit(): return
            d=await state.get_data(); qs=question_rows(); current_index=int(d.get('app_index',0))
            if current_index>=len(qs) or qs[current_index]['question_key']!=key: return await show_app_question(bot,chat,uid,state)
            app=app_row(uid)
            if not app or app['state'] not in ('created','canceled'): return
            q=next((x for x in qs if x['question_key']==key),None)
            if not q or (q['question_type'] or 'text').strip().lower()!='choice': return
            choices=normalize_choices(q['choices'])
            try: choice=choices[int(p[3])]
            except (ValueError,IndexError,TypeError): return await show_app_question(bot,chat,uid,state)
            ok,value,error=validate_answer('choice',choice,choices); log.info('validate %s: %s (%s)',key,ok,error)
            if not ok: return await show_app_question(bot,chat,uid,state)
            answers=d.get('app_answers',{}) or {}; answers[key]=value
            idx=next(i for i,x in enumerate(qs) if x['question_key']==key)
            await state.update_data(app_answers=answers,app_index=idx+1)
            return await show_app_question(bot,chat,uid,state)
        if action=='back':
            d=await state.get_data(); idx=int(d.get('app_index',0)); qs=question_rows()
            stack=list(d.get('navigation_stack') or [])
            if stack and stack[-1].get('screen')=='input':
                stack.pop(); await state.update_data(navigation_stack=stack)
            if idx<=0:
                await state.clear(); await navigation.reset(state,'main_menu'); await state.update_data(is_admin=False)
                return await home(bot,chat,uid,state)
            await state.update_data(app_index=max(0,idx-1)); return await show_app_question(bot,chat,uid,state)
        if action=='cancel':
            await state.clear(); await navigation.reset(state,'main_menu'); await state.update_data(is_admin=False)
            return await home(bot,chat,uid,state)
        if action=='submit':
            if execute('SELECT 1 FROM blacklist WHERE user_id=?',(uid,),one=True): return await safe_edit(bot,chat,uid,'Подача заявки недоступна. Обратитесь к администрации.',kb(nav()),state)
            current_app=app_row(uid)
            if not current_app or current_app['state'] not in ('created','canceled'): return await safe_edit(bot,chat,uid,'Заявка сейчас недоступна для отправки.',kb(nav()),state)
            d=await state.get_data(); answers=d.get('app_answers',{}) or {}; qs=question_rows()
            for q in qs:
                key=q['question_key']; raw=answers.get(key)
                if raw is not None and str(raw).strip()!='':
                    ok,_,error=validate_answer((q['question_type'] or 'text').strip().lower(),str(raw),q['choices'])
                    log.info('validate %s: %s (%s)',key,ok,error)
            answers,invalid=validate_application_answers(qs,answers)
            if invalid:
                await state.update_data(app_index=0,app_answers=answers)
                return await safe_edit(bot,chat,uid,'<b>Заявка не отправлена. Заполните:</b>\n'+'\n'.join(esc(x) for x in invalid),kb([[('Заполнить заново','app:restart')],[('← Назад','app:back')]]),state)
            execute("UPDATE applications SET state='sended',answers=?,tag=?,created_at=CURRENT_TIMESTAMP,comment=NULL,reviewed_by=NULL,reviewed_at=NULL,join_notice_status='pending',join_notice_at=NULL WHERE user=?",(json.dumps(answers,ensure_ascii=False),call.from_user.username,uid))
            await state.clear(); await navigation.reset(state,'main_menu'); await state.update_data(is_admin=False)
            await safe_edit(bot,chat,uid,esc(get_text('application_sent_text')),kb([[('Информация о заявке','menu:status')]]),state)
            await notify_new_application(bot,uid); return
        if action=='restart':
            await state.update_data(app_index=0); return await show_app_question(bot,chat,uid,state)
        if action=='review':
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            await state.update_data(current_review_uid=None)
            return await review_next(bot,chat,uid,state)
        if action=='skipreview':
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            d=await state.get_data(); previous=d.get('current_review_uid')
            if previous: unlock_app(int(previous),uid)
            return await review_next(bot,chat,uid,state)
        if action=='search':
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            await set_input(state,'application_search','query','text','search',{})
            return await safe_edit(bot,chat,uid,'Введите ID пользователя, @username или часть username:',kb([[('← Назад','nav:back')]]),state)
        if action=='searchpage':
            d=await state.get_data(); return await show_search_results(bot,chat,uid,state,d.get('search_query',''),max(0,int(p[2])))
        if action=='open':
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            target=int(p[2]); d=await state.get_data();
            if d.get('search_query'): await push_screen(state,'search_results',{'page':int(d.get('search_page',0))})
            await push_screen(state,'application_card',{'target':target}); return await show_application_card(bot,chat,uid,state,target)
        if action=='lock':
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            target=int(p[2]); ok,owner=lock_app(target,uid)
            if not ok: return await safe_edit(bot,chat,uid,f'[!] Заявка заблокирована администратором <code>{owner}</code>.',kb(nav()),state)
            return await show_application_card(bot,chat,uid,state,target)
        if action=='approve':
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            target=int(p[2]); ok,rcon_msg=await approve_application(bot,target,uid)
            if not ok: return await safe_edit(bot,chat,uid,esc(rcon_msg or 'Не удалось одобрить заявку.'),kb(nav()),state)
            await push_screen(state,'approval_result',{'target':target})
            summary='Заявка одобрена.'
            if rcon_msg: summary+='\nRCON: '+esc(rcon_msg)
            return await safe_edit(bot,chat,uid,summary,kb([[('Следующая заявка','app:review:0')],[('← Назад','nav:back')]]),state)
        if action=='decline':
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            target=int(p[2]); await push_screen(state,'decline_options',{'target':target}); r=execute('SELECT id,template_text FROM decline_templates ORDER BY id',all=True) or []
            rows=[[(f'#{x["id"]} — {x["template_text"][:24]}',f'app:declinetpl:{target}:{x["id"]}')] for x in r]
            rows += [[('Свой текст','app:declinetext:'+str(target)),('Окончательный отказ','app:declinefinal:'+str(target))]]+nav('app:open:'+str(target))
            return await safe_edit(bot,chat,uid,'<b>Выберите причину отказа</b>',kb(rows),state)
        if action=='declinetpl':
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            target,tid=int(p[2]),int(p[3]); r=execute('SELECT template_text FROM decline_templates WHERE id=?',(tid,),one=True)
            if not r: return await safe_edit(bot,chat,uid,'Шаблон не найден.',kb(nav()),state)
            return await finish_decline(bot,chat,uid,state,target,r['template_text'])
        if action in ('declinetext','declinefinal'):
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            target=int(p[2]); await set_input(state,'decline_reason','reason','text','review',{'target':target,'final':action=='declinefinal'})
            return await safe_edit(bot,chat,uid,'Введите причину отказа:',kb([[('← Назад','nav:back')]]),state)
        if action=='resend':
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            target=int(p[2]); r=app_row(target)
            if not r or r['state']!='applied': return await safe_edit(bot,chat,uid,'Заявка не одобрена.',kb(nav()),state)
            link=await user_invite_link(bot,target,regenerate=True)
            log_admin_action(uid,'повторно отправил ссылку',target)
            try: await bot.send_message(target,strip_emoji(f'Ваша ссылка для вступления: {esc(link)}'),parse_mode=ParseMode.HTML) if link else None
            except Exception: pass
            return await show_application_card(bot,chat,uid,state,target)
        if action=='retry':
            if not auth.is_admin(uid): return await denied(bot,chat,uid,state)
            target=int(p[2])
            if execute('SELECT 1 FROM blacklist WHERE user_id=?',(target,),one=True): return await safe_edit(bot,chat,uid,'Сначала удалите пользователя из чёрного списка.',kb(nav()),state)
            r=app_row(target)
            if not r or r['state']!='canceled': return await safe_edit(bot,chat,uid,'Повторная попытка недоступна.',kb(nav()),state)
            save_history(target,r['tag'],'canceled',r['comment'],r['answers'],uid)
            execute("UPDATE applications SET state='created',comment=NULL,answers='{}',locked_by=NULL,locked_at=NULL WHERE user=? AND state='canceled'",(target,))
            log_admin_action(uid,'разрешил повторную подачу заявки',target)
            try: await bot.send_message(target,'Администрация разрешила подать заявку повторно. Нажмите «Подать заявку» в главном меню.')
            except Exception: pass
            await send_fresh_menu(bot,target)
            return await show_application_card(bot,chat,uid,state,target)
        if action=='settings':
            if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
            r=execute('SELECT is_open FROM applications_settings LIMIT 1',one=True); opened=bool(r['is_open']) if r else True
            return await safe_edit(bot,chat,uid,f'<b>Подача заявок</b>\nСейчас: {"открыта" if opened else "закрыта"}',kb([[('Закрыть' if opened else 'Открыть','app:toggle')]]+nav()),state)
        if action=='toggle':
            if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
            before=execute('SELECT is_open FROM applications_settings LIMIT 1',one=True)
            after=not bool(before['is_open']) if before else False
            execute('UPDATE applications_settings SET is_open=?,updated_by=?',(int(after),uid))
            log_admin_action(uid,'изменил приём заявок',None,'открыл' if after else 'закрыл')
            return await callback_router_refresh_settings(bot,chat,uid,state)
    if ns=='build': return await features.build_callback(bot,chat,uid,state,p)
    if ns=='cfg': return await features.cfg_callback(bot,chat,uid,state,p)
    if ns=='ownerlog':
        if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
        action=p[1] if len(p)>1 else ''
        if action=='menu':
            await push_screen(state,'recent_actions',{'page':0})
            return await show_recent_actions(bot,chat,uid,state,0)
        if action=='page':
            page=max(0,int(p[2]))
            await navigation.replace_current(state,'recent_actions',{'page':page})
            return await show_recent_actions(bot,chat,uid,state,page)
    if ns=='rcon':
        if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
        action=p[1] if len(p)>1 else ''
        if action=='menu':
            await push_screen(state,'rcon_settings',{})
            return await render_screen('rcon_settings',{},bot,chat,uid,state)
        if action=='toggle':
            row=execute('SELECT id,is_enabled FROM rcon_settings ORDER BY id LIMIT 1',one=True)
            if not row: execute('INSERT INTO rcon_settings(is_enabled,updated_by) VALUES(0,?)',(uid,)); row=execute('SELECT id,is_enabled FROM rcon_settings ORDER BY id LIMIT 1',one=True)
            new_enabled=not bool(row['is_enabled'])
            execute('UPDATE rcon_settings SET is_enabled=?,updated_by=?,updated_at=CURRENT_TIMESTAMP WHERE id=?',(int(new_enabled),uid,row['id']))
            log_admin_action(uid,'изменил настройку RCON',None,'включил' if new_enabled else 'выключил')
            return await render_screen('rcon_settings',{},bot,chat,uid,state)
        if action in ('test','list'):
            command='list' if action=='test' else os.getenv('RCON_CHECK_COMMAND','whitelist list')
            ok,response=await rcon.rcon_execute(command)
            await push_screen(state,'rcon_result',{'text':response,'ok':ok})
            label='Ответ RCON' if ok else 'Ошибка RCON'
            return await safe_edit(bot,chat,uid,f'<b>{label}</b>\n{esc(response)}',kb([[('← Назад','nav:back')]]),state)
    if ns=='q':
        if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
        a=p[1]
        if a=='resumeadd':
            await set_input(state,'question_add_key','key','text','questions',{})
            return await safe_edit(bot,chat,uid,'Введите уникальный ключ вопроса (латиница, цифры, _):',kb([[('← Назад','nav:back')]]),state)
        if a=='type':
            typ=p[2]
            if typ not in ('text','number','nick','choice'): return await denied(bot,chat,uid,state)
            d=await state.get_data(); draft=d.get('draft_question',{}); draft['type']=typ; await state.update_data(draft_question=draft)
            await set_input(state,'question_add_text','question_text','text','questions',{})
            return await safe_edit(bot,chat,uid,'Введите текст вопроса:',kb([[('← Назад','nav:back')]]),state)
        if a=='saveadd':
            d=await state.get_data(); draft=d.get('draft_question',{})
            if not draft.get('key') or not draft.get('text') or not draft.get('display') or (draft.get('type')=='choice' and len(draft.get('choices') or [])<2):
                return await safe_edit(bot,chat,uid,'Не все данные вопроса заполнены.',kb([[('← Назад','nav:back')]]),state)
            execute('INSERT INTO questions(question_key,question_text,display_text,order_num,question_type,choices) VALUES(?,?,?,COALESCE((SELECT MAX(order_num)+1 FROM questions),1),?,?)',(draft['key'],draft['text'],draft['display'],draft.get('type','text'),json.dumps(draft.get('choices'),ensure_ascii=False) if draft.get('choices') else None))
            log_admin_action(uid,'добавил вопрос',None,draft['key'])
            await state.update_data(draft_question=None,input_context=None); await state.set_state(None); await navigation.back(state)
            return await show_questions_menu(bot,chat,uid,state)
        if a=='editchoices':
            d=await state.get_data(); draft=d.get('draft_question',{})
            await set_input(state,'question_add_choices','choices','text','questions',{})
            return await safe_edit(bot,chat,uid,'Введите варианты ответа по одному в строке:',kb([[('← Назад','nav:back')]]),state)
        if a=='edittype':
            key=p[2]; await push_screen(state,'question_type_edit',{'key':key})
            return await safe_edit(bot,chat,uid,'<b>Тип вопроса:</b>',kb([[('Текст','q:settype:'+key+':text'),('Число','q:settype:'+key+':number')],[('Ник Minecraft','q:settype:'+key+':nick'),('Выбор из вариантов','q:settype:'+key+':choice')],[('← Назад','nav:back')]]),state)
        if a=='settype':
            key=p[2]; typ=p[3]
            if typ not in ('text','number','nick','choice'): return await denied(bot,chat,uid,state)
            if typ!='choice':
                execute('UPDATE questions SET question_type=?,choices=NULL WHERE question_key=?',(typ,key))
                log_admin_action(uid,'изменил тип вопроса',None,f'{key}: {typ}')
                await navigation.back(state)
            if typ=='choice':
                await state.update_data(edit_question_key=key)
                await set_input(state,'question_edit_choices','choices','text','question_item',{'key':key})
                return await safe_edit(bot,chat,uid,'Введите варианты ответа (по одному в строке, минимум 2):',kb([[('← Назад','nav:back')]]),state)
            return await show_question_item(bot,chat,uid,state,key)
        if a=='list': await push_screen(state,'questions',{'page':int(p[2])}); return await render_screen('questions',{'page':int(p[2])},bot,chat,uid,state)
        if a=='page': await navigation.replace_current(state,'questions',{'page':int(p[2])}); return await render_screen('questions',{'page':int(p[2])},bot,chat,uid,state)
        if a=='item': await push_screen(state,'question_item',{'key':p[2]}); return await render_screen('question_item',{'key':p[2]},bot,chat,uid,state)
        if a=='add': await push_screen(state,'question_add',{}); await set_input(state,'question_add_key','key','text','questions',{}); return await safe_edit(bot,chat,uid,'Введите уникальный ключ вопроса (латиница, цифры, _):',kb([[('← Назад','nav:back')]]),state)
        if a in ('edittext','editdisplay'):
            key=p[2]; col='question_text' if a=='edittext' else 'display_text'
            if not execute('SELECT 1 FROM questions WHERE question_key=?',(key,),one=True): return await show_questions_menu(bot,chat,uid,state)
            await set_input(state,'question_edit_text' if col=='question_text' else 'question_edit_display','value','text','questions',{'key':key})
            return await safe_edit(bot,chat,uid,'Введите новое значение:',kb([[('← Назад','nav:back')]]),state)
        if a=='delete':
            key=p[2]; await push_screen(state,'question_delete_confirm',{'key':key}); return await safe_edit(bot,chat,uid,f'Подтвердите удаление вопроса <code>{esc(key)}</code>.',kb([[('Да','q:confirmdelete:'+key)], [('← Назад','nav:back')]]),state)
        if a=='confirmdelete':
            execute('DELETE FROM questions WHERE question_key=?',(p[2],))
            log_admin_action(uid,'удалил вопрос',None,p[2])
            await navigation.back(state); await navigation.back(state); return await show_questions_menu(bot,chat,uid,state)
    if ns=='txt':
        if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
        a=p[1]
        if a=='list': await push_screen(state,'texts',{'page':int(p[2])}); return await render_screen('texts',{'page':int(p[2])},bot,chat,uid,state)
        if a=='page': await navigation.replace_current(state,'texts',{'page':int(p[2])}); return await render_screen('texts',{'page':int(p[2])},bot,chat,uid,state)
        if a=='item': await push_screen(state,'text_item',{'key':p[2]}); return await render_screen('text_item',{'key':p[2]},bot,chat,uid,state)
        if a in ('edit','editformat'):
            key=p[2]
            if not execute('SELECT 1 FROM texts WHERE text_key=?',(key,),one=True): return await show_texts_menu(bot,chat,uid,state)
            # Editing is a deeper input task; Back intentionally returns to the text list.
            await navigation.back(state)
            await set_input(state,'text_edit' if a=='edit' else 'text_format','value','text','texts',{'key':key})
            return await safe_edit(bot,chat,uid,'Введите новый текст:' if a=='edit' else 'Введите формат: HTML, Markdown или MarkdownV2',kb([[('← Назад','nav:back')]]),state)
        if a=='format': return await show_texts_menu(bot,chat,uid,state)
    if ns=='adm':
        if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
        a=p[1]
        if a=='list': await push_screen(state,'admins',{'page':int(p[2])}); return await render_screen('admins',{'page':int(p[2])},bot,chat,uid,state)
        if a=='page': await navigation.replace_current(state,'admins',{'page':int(p[2])}); return await render_screen('admins',{'page':int(p[2])},bot,chat,uid,state)
        if a=='item':
            target=int(p[2]); await push_screen(state,'admin_item',{'target':target}); return await render_screen('admin_item',{'target':target},bot,chat,uid,state)
        if a in ('add','remove'):
            await set_input(state,'admin_add' if a=='add' else 'admin_remove','id','int','admins',{})
            return await safe_edit(bot,chat,uid,'Введите Telegram ID пользователя:',kb([[('← Назад','nav:back')]]),state)
        if a=='removeconfirm':
            target=int(p[2]); await push_screen(state,'admin_delete_confirm',{'target':target})
            if auth.is_main_admin(target): return await safe_edit(bot,chat,uid,'Главного администратора удалить нельзя.',kb(nav()),state)
            return await safe_edit(bot,chat,uid,f'Удалить администратора {target}?',kb([[('Да','adm:delete:'+str(target))]]+nav()),state)
        if a=='delete':
            target=int(p[2])
            if auth.is_main_admin(target): return await safe_edit(bot,chat,uid,'Главного администратора удалить нельзя.',kb(nav()),state)
            auth.remove_admin(target)
            log_admin_action(uid,'удалил администратора',target)
            await navigation.back(state); await navigation.back(state); return await show_admins(bot,chat,uid,state)
    if ns=='bl':
        if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
        a=p[1]
        if a=='list': await push_screen(state,'blacklist',{'page':int(p[2])}); return await render_screen('blacklist',{'page':int(p[2])},bot,chat,uid,state)
        if a=='page': await navigation.replace_current(state,'blacklist',{'page':int(p[2])}); return await render_screen('blacklist',{'page':int(p[2])},bot,chat,uid,state)
        if a=='item': await push_screen(state,'blacklist_item',{'target':int(p[2])}); return await render_screen('blacklist_item',{'target':int(p[2])},bot,chat,uid,state)
        if a=='add': await set_input(state,'blacklist_add_user','user','text','blacklist',{}); return await safe_edit(bot,chat,uid,'Введите ID пользователя или @username:',kb([[('← Назад','nav:back')]]),state)
        if a=='search': await set_input(state,'blacklist_search','query','text','blacklist',{}); return await safe_edit(bot,chat,uid,'Введите ID или часть username:',kb([[('← Назад','nav:back')]]),state)
        if a=='delete':
            await push_screen(state,'blacklist_delete_confirm',{'target':int(p[2])}); return await safe_edit(bot,chat,uid,f'Удалить пользователя <code>{p[2]}</code> из чёрного списка?',kb([[('Да','bl:confirmdelete:'+p[2])]]+nav()),state)
        if a=='confirmdelete':
            target=int(p[2]); execute('DELETE FROM blacklist WHERE user_id=?',(target,))
            log_admin_action(uid,'удалил из чёрного списка',target)
            await navigation.back(state); await navigation.back(state); return await show_blacklist(bot,chat,uid,state)
    if ns=='tpl':
        if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
        a=p[1]
        if a=='list': await push_screen(state,'templates',{'page':int(p[2])}); return await render_screen('templates',{'page':int(p[2])},bot,chat,uid,state)
        if a=='page': await navigation.replace_current(state,'templates',{'page':int(p[2])}); return await render_screen('templates',{'page':int(p[2])},bot,chat,uid,state)
        if a=='item': await push_screen(state,'template_item',{'target':int(p[2])}); return await render_screen('template_item',{'target':int(p[2])},bot,chat,uid,state)
        if a=='add': await set_input(state,'template_add','text','text','templates',{}); return await safe_edit(bot,chat,uid,'Введите текст шаблона:',kb([[('← Назад','nav:back')]]),state)
        if a=='delete':
            await push_screen(state,'template_delete_confirm',{'target':int(p[2])}); return await safe_edit(bot,chat,uid,f'Удалить шаблон #{p[2]}?',kb([[('Да','tpl:confirmdelete:'+p[2])]]+nav()),state)
        if a=='confirmdelete':
            execute('DELETE FROM decline_templates WHERE id=?',(int(p[2]),))
            log_admin_action(uid,'удалил шаблон отказа',None,f'#{p[2]}')
            await navigation.back(state); await navigation.back(state); return await show_templates(bot,chat,uid,state)
    if ns=='inv':
        if p[1]=='get':
            if app_status(uid)!='applied': return await safe_edit(bot,chat,uid,'Ссылка доступна только после одобрения заявки.',kb(nav()),state)
            link=await user_invite_link(bot,uid)
            return await safe_edit(bot,chat,uid,f'Ваша ссылка: {esc(link or "Ссылка пока недоступна. Обратитесь к администрации.")}',kb(nav()),state)
        if not auth.is_main_admin(uid): return await denied(bot,chat,uid,state)
        a=p[1]
        if a=='menu': await push_screen(state,'invites',{}); return await render_screen('invites',{},bot,chat,uid,state)
        if a=='toggle':
            before=invites.settings()['enabled']; after=not before
            execute('UPDATE invite_settings SET is_enabled=?,updated_by=?',(int(after),uid))
            log_admin_action(uid,'изменил настройку ссылок',None,'включил' if after else 'выключил')
            return await render_screen('invites',{},bot,chat,uid,state)
        if a=='auto':
            before=invites.settings()['auto']; after=not before
            execute('UPDATE invite_settings SET auto_approve=?,updated_by=?',(int(after),uid))
            log_admin_action(uid,'изменил автоодобрение заявок на вступление',None,'включил' if after else 'выключил')
            return await render_screen('invites',{},bot,chat,uid,state)
        if a=='chat': await set_input(state,'invite_chat','chat','chat_id','invites',{}); return await safe_edit(bot,chat,uid,'Введите числовой ID чата. Бот должен быть администратором:',kb([[('← Назад','nav:back')]]),state)
        if a=='topic_toggle':
            if not execute("SELECT 1 FROM questions WHERE question_key='nick' LIMIT 1",one=True):
                execute('UPDATE invite_settings SET join_topic_enabled=0,updated_by=?',(uid,))
                return await show_invites(bot,chat,uid,state)
            current=invites.settings()
            if not current.get('chat_id'):
                return await safe_edit(bot,chat,uid,'Сначала задайте ID чата для приглашений.',kb(nav()),state)
            if not current['join_topic_enabled'] and (not current.get('join_topic_id') or int(current['join_topic_id']) <= 0):
                return await safe_edit(bot,chat,uid,'Укажите корректный JOIN_NOTICE_TOPIC_ID в .env и перезапустите бота.',kb(nav()),state)
            new_enabled=not bool(current['join_topic_enabled'])
            execute('UPDATE invite_settings SET join_topic_enabled=?,updated_by=?',(int(new_enabled),uid))
            log_admin_action(uid,'изменил отправку уведомлений после вступления',None,'включил' if new_enabled else 'выключил')
            return await show_invites(bot,chat,uid,state)
        if a=='generate':
            link=await invites.generate(bot,None,remember=True); return await safe_edit(bot,chat,uid,f'Ссылка: {esc(link or "Не удалось создать ссылку. Проверьте настройки и права бота.")}',kb(nav('inv:menu')),state)
        if a=='show': return await safe_edit(bot,chat,uid,f'Последняя ссылка: {esc(invites.settings()["last_link"] or "нет")}',kb(nav('inv:menu')),state)

async def callback_router_refresh_settings(bot,chat,uid,state):
    r=execute('SELECT is_open FROM applications_settings LIMIT 1',one=True); opened=bool(r['is_open']) if r else True
    return await safe_edit(bot,chat,uid,f'<b>Подача заявок</b>\nСейчас: {"открыта" if opened else "закрыта"}',kb([[('Закрыть' if opened else 'Открыть','app:toggle')]]+nav()),state)

@router.message(CommandStart())
async def start(message:Message,state:FSMContext):
    """Reliable /start entry point: send a fresh menu first, delete /start only after success."""
    uid = int(message.from_user.id) if message.from_user else 0
    chat_id = int(message.chat.id)
    event_id = getattr(message, "message_id", None)
    if not uid:
        log.warning("START ignored: no from_user chat_id=%s message_id=%s chat_type=%s",
                    chat_id, event_id, getattr(message.chat, "type", None))
        return

    log.info("START received: user_id=%s chat_id=%s message_id=%s chat_type=%s",
             uid, chat_id, event_id, message.chat.type)
    sent = None
    is_admin = False
    try:
        try:
            await state.clear()
            log.info("START step=state_cleared user_id=%s", uid)
        except Exception:
            log.exception("START step=state_clear_failed user_id=%s", uid)

        try:
            touch_user(message.from_user)
            log.info("START step=user_touched user_id=%s", uid)
        except Exception:
            log.exception("START step=user_touch_failed user_id=%s", uid)

        try:
            is_admin = bool(auth.is_admin(uid))
            log.info("START step=role_resolved user_id=%s is_admin=%s", uid, is_admin)
        except Exception:
            log.exception("START step=role_resolve_failed user_id=%s", uid)

        if not is_admin:
            try:
                execute("INSERT OR IGNORE INTO applications(user,tag,state,answers) VALUES(?,?,'created','{}')",
                        (uid, message.from_user.username))
                log.info("START step=application_initialized user_id=%s", uid)
            except Exception:
                log.exception("START step=application_init_failed user_id=%s", uid)

        try:
            await navigation.reset(state, 'admin_menu' if is_admin else 'main_menu')
            await state.update_data(is_admin=is_admin, input_context=None)
            log.info("START step=navigation_reset user_id=%s screen=%s",
                     uid, 'admin_menu' if is_admin else 'main_menu')
        except Exception:
            log.exception("START step=navigation_reset_failed user_id=%s", uid)

        try: await features.cleanup_media(message.bot, chat_id, uid)
        except Exception: log.exception('START step=media_cleanup_failed user_id=%s', uid)
        # Always send a NEW menu message; never trust a possibly stale anchor.
        try:
            builder = screens.SCREENS['admin_menu' if is_admin else 'main_menu']
            menu_text, menu_markup = await builder(message.bot, chat_id, uid, state, {})
            log.info("START step=menu_built user_id=%s screen=%s text_len=%s buttons=%s",
                     uid, 'admin_menu' if is_admin else 'main_menu',
                     len(menu_text or ''), sum(len(row) for row in menu_markup.inline_keyboard) if menu_markup else 0)
            sent = await message.bot.send_message(
                chat_id, menu_text, reply_markup=menu_markup,
                parse_mode=ParseMode.HTML, disable_web_page_preview=True
            )
            log.info("START step=menu_sent user_id=%s chat_id=%s menu_message_id=%s",
                     uid, chat_id, sent.message_id)
        except Exception:
            log.exception("START step=normal_menu_failed user_id=%s chat_id=%s", uid, chat_id)

        if sent is None:
            try:
                fallback_rows = ([[('Открыть панель администратора', 'menu:home')]] if is_admin
                                 else [[('О сервере', 'menu:server')], [('Подать заявку', 'app:start')]])
                sent = await message.bot.send_message(
                    chat_id, 'Главное меню Lavender Park', reply_markup=kb(fallback_rows),
                    disable_web_page_preview=True
                )
                log.warning("START step=fallback_menu_sent user_id=%s chat_id=%s menu_message_id=%s",
                            uid, chat_id, sent.message_id)
            except Exception:
                log.exception("START step=fallback_menu_failed user_id=%s chat_id=%s", uid, chat_id)

        if sent is not None:
            try:
                set_anchor(chat_id, uid, sent.message_id)
                await state.update_data(anchor_message_id=sent.message_id)
                log.info("START step=anchor_saved user_id=%s message_id=%s", uid, sent.message_id)
            except Exception:
                log.exception("START step=anchor_save_failed user_id=%s message_id=%s", uid, sent.message_id)

            try:
                await remove_legacy_keyboard(message.bot, chat_id, uid)
            except Exception:
                log.exception("START step=legacy_keyboard_cleanup_failed user_id=%s", uid)

            if is_admin:
                try:
                    await refresh_admin_pending_notice(message.bot, uid)
                except Exception:
                    log.exception("START step=pending_notice_refresh_failed user_id=%s", uid)

            try:
                await message.delete()
                log.info("START step=command_deleted user_id=%s command_message_id=%s", uid, event_id)
            except (TelegramBadRequest, TelegramForbiddenError) as exc:
                log.warning("START step=command_delete_denied user_id=%s message_id=%s error=%s",
                            uid, event_id, exc)
            except Exception:
                log.exception("START step=command_delete_failed user_id=%s message_id=%s", uid, event_id)
        else:
            log.error("START finished_without_menu: keeping /start message user_id=%s chat_id=%s",
                      uid, chat_id)
    except Exception:
        log.exception("START unexpected fatal error user_id=%s chat_id=%s", uid, chat_id)

@router.message(Command('approve'))
async def manual_approve(message:Message):
    if not message.from_user or not auth.is_admin(message.from_user.id): return
    touch_user(message.from_user)
    parts=(message.text or '').split()
    if len(parts)!=2 or not parts[1].isdigit():
        await safe_edit(message.bot,message.chat.id,message.from_user.id,'Использование: /approve user_id',kb(nav()))
        return
    target=int(parts[1]); r=app_row(target); s=invites.settings()
    if not r or r['state']!='applied' or not s['chat_id']:
        await safe_edit(message.bot,message.chat.id,message.from_user.id,'Пользователь не найден, заявка не одобрена или чат приглашений не настроен.',kb(nav()))
        return
    try:
        await message.bot.approve_chat_join_request(chat_id=int(s['chat_id']),user_id=target)
        await maybe_send_join_topic_notice(message.bot,target)
        await safe_edit(message.bot,message.chat.id,message.from_user.id,f'[ok] Вступление одобрено для {user_mention(target)}.',kb(nav()))
    except Exception as e:
        await safe_edit(message.bot,message.chat.id,message.from_user.id,f'[!] Не удалось одобрить вступление: {esc(e)}',kb(nav()))
    await delete_input(message)

@router.message(Form.waiting_for_input)
async def input_handler(message:Message,state:FSMContext):
    if message.chat.type!='private' or not message.from_user: return
    touch_user(message.from_user); await remove_legacy_keyboard(message.bot,message.chat.id,message.from_user.id)
    banned,remaining=check_spam(message.from_user.id)
    if banned:
        await delete_input(message)
        row=get_session(message.chat.id,message.from_user.id)
        if row: await safe_edit(message.bot,message.chat.id,message.from_user.id,f'[!] Слишком много запросов. Повторите через {remaining} сек.',kb(nav()),state)
        return
    await handle_input(message,state)

@router.message(features.is_trigger_message)
async def group_trigger(message:Message,bot:Bot):
    """Trigger replies work only in the configured group; other chats never reach this handler."""
    try: await features.handle_trigger_message(message,bot)
    except Exception: log.exception('group trigger handler failed')

@router.message_reaction()
async def admin_reaction(event:MessageReactionUpdated,bot:Bot):
    try: await features.handle_reaction(event,bot)
    except Exception: log.exception('reaction handler failed')

@router.message(F.text)
async def stray_text(message:Message,state:FSMContext):
    if message.chat.type!='private' or not message.from_user: return
    touch_user(message.from_user); await remove_legacy_keyboard(message.bot,message.chat.id,message.from_user.id)
    # Recover an admin text-input flow if the FSM state was lost but its context survived.
    data=await state.get_data()
    if data.get('input_context') and auth.is_admin(message.from_user.id):
        log.warning('Recovering text input from fallback handler: user_id=%s action=%s state=%s', message.from_user.id, data['input_context'].get('action'), await state.get_state())
        await state.set_state(Form.waiting_for_input)
        return await handle_input(message,state)
    # Ignore unrelated chat text. The only supported free-text flow is the universal input state.
    if auth.is_admin(message.from_user.id): return
    banned,remaining=check_spam(message.from_user.id)
    if banned:
        await delete_input(message); return

@router.chat_member()
async def chat_member_updated(event:ChatMemberUpdated,bot:Bot):
    """Catch the actual join event; approval alone is not enough to post the notice."""
    try:
        settings=invites.settings()
        if not settings.get('chat_id') or str(event.chat.id)!=str(settings['chat_id']):
            return
        old_present=_chat_member_is_present(event.old_chat_member)
        new_present=_chat_member_is_present(event.new_chat_member)
        if old_present or not new_present:
            return
        touch_user(event.new_chat_member.user)
        target=int(event.new_chat_member.user.id)
        log.info('User joined configured chat: user_id=%s chat_id=%s',target,event.chat.id)
        await maybe_send_join_topic_notice(bot,target)
    except Exception:
        log.exception('chat_member update handler failed: chat_id=%s',getattr(getattr(event,'chat',None),'id',None))


@router.chat_join_request()
async def join_request(req:ChatJoinRequest,bot:Bot):
    touch_user(req.from_user)
    s=invites.settings()
    if not s['chat_id'] or str(req.chat.id)!=str(s['chat_id']): return
    try:
        member=await bot.get_chat_member(req.chat.id,req.from_user.id)
        if member.status in ('member','administrator','creator'):
            try: await req.decline()
            except Exception: log.exception('join request decline for existing member failed')
            return
    except TelegramBadRequest:
        pass
    except Exception:
        log.exception('could not verify join-request membership')
    if execute('SELECT 1 FROM blacklist WHERE user_id=?',(req.from_user.id,),one=True):
        try: await req.decline()
        except Exception: log.exception('join request from blacklisted user decline failed')
        return
    row=execute('SELECT state FROM applications WHERE user=?',(req.from_user.id,),one=True)
    if not row or row['state']!='applied':
        try: await req.decline()
        except Exception: log.exception('join request decline failed')
        return
    if s['auto']:
        try: await req.approve()
        except Exception: log.exception('join request approval failed')
        else:
            await maybe_send_join_topic_notice(bot,req.from_user.id)
            try: await bot.send_message(req.from_user.id,'Вы приняты в Lavender Park.')
            except Exception: log.exception('could not send join approval confirmation: user_id=%s',req.from_user.id)


async def apply_menu_button(bot:Bot):
    """Show the Mini App as the bot's menu button while it is active; otherwise restore the default."""
    from aiogram.types import MenuButtonWebApp, MenuButtonDefault, WebAppInfo
    if settings_store.miniapp_active():
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text='Открыть',web_app=WebAppInfo(url=settings_store.miniapp_url())))
    else:
        await bot.set_chat_menu_button(menu_button=MenuButtonDefault())

async def on_settings_changed(bot:Bot,key:str):
    try: await apply_menu_button(bot)
    except Exception: log.exception('could not update the chat menu button')

def bind_webapp(bot:Bot):
    async def is_member(uid):
        s=invites.settings()
        if not s.get('chat_id'): return False
        try:
            m=await bot.get_chat_member(chat_id=int(s['chat_id']),user_id=uid)
            return m.status in ('member','administrator','creator')
        except Exception: return False
    async def notify_user(uid,text):
        try: await bot.send_message(uid,strip_emoji(text))
        except Exception: log.warning('could not notify %s',uid)
    async def send_item(uid,item):
        return await features._send_by_kind(bot,uid,item.get('type','document'),item['file_id'],item)
    webapp.bind(person_name=person_name,get_text=get_text,reviewer_for_application=reviewer_for_application,send_item=send_item,safe_rich_html=safe_rich_html,
        is_chat_member=is_member,notify_new_application=lambda uid:notify_new_application(bot,uid),
        user_invite_link=lambda uid,regenerate=False:user_invite_link(bot,uid,regenerate),
        approve_application=lambda target,admin:approve_application(bot,target,admin),lock_app=lock_app,save_history=save_history,
        log_admin_action=log_admin_action,refresh_admin_pending_notice=lambda:refresh_admin_pending_notice(bot),notify_user=notify_user,
        send_fresh_menu=lambda uid:send_fresh_menu(bot,uid),invite_settings=invites.settings,
        touch_user=lambda u:touch_user(SimpleNamespace(id=u['id'],username=u.get('username'),first_name=u.get('first_name'),last_name=u.get('last_name'))))

features.bind(on_settings_changed=on_settings_changed,safe_edit=safe_edit,esc=esc,strip_emoji=strip_emoji,set_input=set_input,push_screen=push_screen,log_admin_action=log_admin_action,denied=denied,delete_input=delete_input,get_session=get_session,get_text=get_text,home=home)


async def review_lock_cleanup_loop():
    """Release abandoned review locks independently of admin page refreshes."""
    while True:
        try:
            await asyncio.sleep(30)
            try: minutes=max(1,min(240,int(settings_store.get('review.lock_minutes'))))
            except Exception: minutes=15
            cutoff=(datetime.now(timezone.utc)-timedelta(minutes=minutes)).isoformat()
            rows=execute("SELECT user FROM applications WHERE state='sended' AND locked_by IS NOT NULL AND locked_at IS NOT NULL AND locked_at<?",(cutoff,),all=True) or []
            if rows:
                with transaction(immediate=True) as c:
                    c.execute("UPDATE applications SET locked_by=NULL,locked_at=NULL WHERE state='sended' AND locked_at<?",(cutoff,))
                log.info('Automatically released %s stale application review locks',len(rows))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('review lock cleanup failed')

async def main():
    if not TOKEN: raise RuntimeError('Не задан API_TOKEN')
    db.init_db(); db.backup_database()
    bot=Bot(TOKEN,session=AiohttpSession(timeout=30))
    bind_webapp(bot)
    web_runner=None
    lock_cleanup_task=asyncio.create_task(review_lock_cleanup_loop())
    try:
        web_runner=await webapp.start_server(TOKEN,os.getenv('WEBAPP_HOST','0.0.0.0'),int(os.getenv('WEBAPP_PORT','8080')))
    except Exception: log.exception('Mini App server failed to start; the bot continues without it')
    try: await apply_menu_button(bot)
    except Exception: log.exception('could not set the chat menu button')
    dp=Dispatcher(storage=MemoryStorage()); dp.include_router(router)
    log.info('Dispatcher ready: /start handler registered before FSM/text handlers; router=%s', router.name)
    try:
        await dp.start_polling(bot,allowed_updates=dp.resolve_used_update_types(),close_bot_session=False)
    finally:
        lock_cleanup_task.cancel()
        try: await lock_cleanup_task
        except asyncio.CancelledError: pass
        if web_runner is not None:
            try: await web_runner.cleanup()
            except Exception: log.exception('Mini App server shutdown failed')
        await bot.session.close()

if __name__=='__main__': asyncio.run(main())
