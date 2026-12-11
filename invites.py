from aiogram import Bot
from db import execute
import os

def settings():
    r=execute('SELECT chat_id,is_enabled,last_invite_link,last_generated_at,auto_approve,join_topic_enabled,join_topic_id FROM invite_settings ORDER BY id LIMIT 1',one=True)
    raw=os.getenv('JOIN_NOTICE_TOPIC_ID','').strip()
    try:
        topic_id=int(raw) if raw else None
        if topic_id is not None and topic_id <= 0:
            topic_id=None
    except ValueError:
        topic_id=None
    if not r: return {'chat_id':None,'enabled':False,'last_link':None,'last_at':None,'auto':False,'join_topic_enabled':False,'join_topic_id':topic_id}
    return {'chat_id':r['chat_id'],'enabled':bool(r['is_enabled']),'last_link':r['last_invite_link'],'last_at':r['last_generated_at'],'auto':bool(r['auto_approve']),'join_topic_enabled':bool(r['join_topic_enabled']),'join_topic_id':topic_id}

async def generate(bot:Bot, uid:int|None=None, remember:bool=True)->str|None:
    s=settings()
    if not s['enabled'] or not s['chat_id']: return None
    try:
        chat_id=int(s['chat_id'])
        me=await bot.get_me(); member=await bot.get_chat_member(chat_id,me.id)
        if member.status not in ('administrator','creator'): return None
        link=await bot.create_chat_invite_link(chat_id=chat_id,creates_join_request=s['auto'],name=(f'Lavender user {uid}' if uid else 'Lavender invite'))
        if remember: execute('UPDATE invite_settings SET last_invite_link=?,last_generated_at=CURRENT_TIMESTAMP',(link.invite_link,))
        return link.invite_link
    except Exception: return None
