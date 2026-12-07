"""Strict navigation stack helpers for the single-message UI."""
from __future__ import annotations
import hashlib, json, logging

log = logging.getLogger('lavender.navigation')
MAX_DEPTH = 20
ROOTS = {'main_menu', 'admin_menu', 'home'}


def payload_hash(payload: dict | None) -> str:
    raw = json.dumps(payload or {}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


async def current(state):
    data = await state.get_data()
    stack = data.get('navigation_stack') or []
    if stack:
        return stack[-1]
    return {'screen': 'admin_menu' if data.get('is_admin') else 'main_menu', 'payload': {}}


async def push(state, screen: str, payload: dict | None = None):
    """Push the screen being entered; duplicate consecutive entries are collapsed."""
    payload = payload or {}
    data = await state.get_data()
    stack = list(data.get('navigation_stack') or [])
    entry = {'screen': screen, 'payload': payload}
    if stack and stack[-1].get('screen') == screen and stack[-1].get('payload', {}) == payload:
        stack[-1] = entry
    else:
        stack.append(entry)
    if len(stack) > MAX_DEPTH:
        log.warning('navigation stack exceeded %s; trimming oldest entries', MAX_DEPTH)
        stack = stack[-MAX_DEPTH:]
    await state.update_data(navigation_stack=stack, last_screen=screen,
                            last_payload_hash=payload_hash(payload))
    log.debug('nav: %s -> %s', data.get('last_screen'), screen)
    return entry


async def back(state):
    data = await state.get_data()
    stack = list(data.get('navigation_stack') or [])
    if len(stack) > 1:
        stack.pop()
        target = stack[-1]
    else:
        stack = []
        target = {'screen': 'admin_menu' if data.get('is_admin') else 'main_menu', 'payload': {}}
    await state.update_data(navigation_stack=stack, last_screen=target['screen'],
                            last_payload_hash=payload_hash(target.get('payload')))
    log.debug('nav: back -> %s', target['screen'])
    return target


async def reset(state, screen: str, payload: dict | None = None):
    entry = {'screen': screen, 'payload': payload or {}}
    await state.update_data(navigation_stack=[entry], last_screen=screen,
                            last_payload_hash=payload_hash(payload))
    return entry


async def render_screen(screen: str, payload: dict, *, registry: dict, bot, chat_id: int,
                        uid: int, state, safe_edit):
    builder = registry.get(screen)
    if builder is None:
        log.error('unknown screen %r; falling back to main_menu', screen)
        screen = 'admin_menu' if (await state.get_data()).get('is_admin') else 'main_menu'
        builder = registry[screen]
        payload = {}
    text, markup = await builder(bot, chat_id, uid, state, payload)
    return await safe_edit(bot, chat_id, uid, text, markup, state)


async def replace_current(state, screen: str, payload: dict | None = None):
    """Update page/filter payload without creating a new history entry."""
    payload = payload or {}
    data = await state.get_data()
    stack = list(data.get('navigation_stack') or [])
    entry = {'screen': screen, 'payload': payload}
    if stack:
        stack[-1] = entry
    else:
        stack = [entry]
    await state.update_data(navigation_stack=stack, last_screen=screen,
                            last_payload_hash=payload_hash(payload))
    return entry
