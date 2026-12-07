"""Minecraft RCON integration. All blocking socket work runs in a worker thread."""
from __future__ import annotations
import asyncio, logging, os, re
from db import execute
from validation import validate_answer

log = logging.getLogger('lavender.rcon')


def _enabled() -> bool:
    row = execute('SELECT is_enabled FROM rcon_settings ORDER BY id LIMIT 1', one=True)
    return bool(row['is_enabled']) if row else os.getenv('RCON_ENABLED', '0') == '1'


def _sync_execute(command: str) -> tuple[bool, str]:
    host = os.getenv('RCON_HOST', '').strip()
    password = os.getenv('RCON_PASSWORD', '')
    port = int(os.getenv('RCON_PORT', '25575'))
    timeout = float(os.getenv('RCON_TIMEOUT', '5'))
    if not host or not password:
        return False, 'RCON_HOST или RCON_PASSWORD не настроен'
    log.info('RCON command: %s', command)
    try:
        from mcrcon import MCRcon
        with MCRcon(host, password, port=port, timeout=timeout) as client:
            return True, client.command(command)
    except Exception as exc:
        log.warning('RCON request failed: %s', type(exc).__name__)
        return False, str(exc)


async def rcon_execute(command: str) -> tuple[bool, str]:
    if not _enabled():
        return False, 'RCON отключён'
    try:
        return await asyncio.wait_for(asyncio.to_thread(_sync_execute, command),
                                      timeout=float(os.getenv('RCON_TIMEOUT', '5')) + 1)
    except asyncio.TimeoutError:
        return False, 'Таймаут RCON'
    except Exception as exc:
        log.warning('RCON execution failed: %s', type(exc).__name__)
        return False, str(exc)


def _safe_nick(nick: str) -> tuple[bool, str]:
    ok, normalized, error = validate_answer('nick', nick, None)
    return ok, str(normalized) if ok else error


async def is_nick_in_whitelist(nick: str) -> bool:
    ok, clean = _safe_nick(nick)
    if not ok: return False
    success, response = await rcon_execute(os.getenv('RCON_CHECK_COMMAND', 'whitelist list'))
    if not success: return False
    match = re.search(r':\s*(.*)$', response, re.S)
    if not match or 'no whitelisted players' in response.lower(): return False
    names = [x.strip().lower() for x in match.group(1).split(',') if x.strip()]
    return clean.lower() in names


async def add_to_whitelist(nick: str) -> tuple[bool, str]:
    ok, clean = _safe_nick(nick)
    if not ok: return False, clean
    if await is_nick_in_whitelist(clean):
        log.info('RCON whitelist add: %s -> already present', clean)
        return True, 'Уже в вайтлисте'
    command = os.getenv('RCON_WHITELIST_COMMAND', 'whitelist add {nick}').format(nick=clean)
    success, response = await rcon_execute(command)
    log.info('RCON whitelist add: %s -> %s', clean, success)
    return success, response if success else response


async def remove_from_whitelist(nick: str) -> tuple[bool, str]:
    ok, clean = _safe_nick(nick)
    if not ok: return False, clean
    if not await is_nick_in_whitelist(clean): return True, 'Уже отсутствует в вайтлисте'
    command = os.getenv('RCON_REMOVE_COMMAND', 'whitelist remove {nick}').format(nick=clean)
    success, response = await rcon_execute(command)
    log.info('RCON whitelist remove: %s -> %s', clean, success)
    return success, response


def get_rcon_settings():
    row = execute('SELECT id,is_enabled,updated_by,updated_at FROM rcon_settings ORDER BY id LIMIT 1', one=True)
    return dict(row) if row else {'id': None, 'is_enabled': 0, 'updated_by': None, 'updated_at': None}
