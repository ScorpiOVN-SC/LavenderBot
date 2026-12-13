"""Environment loading with a single, predictable precedence.

If the deployment file ``/data/.env`` exists it is the *only* file source: the
project-local ``.env`` is ignored (before, the files were merged and a stale
project ``.env`` or process variable could silently win). Every key that is
present in ``/data/.env`` is authoritative, including over real process
variables; an empty value there means "unset" and removes the key, so an old
value can no longer leak in from elsewhere.

Without ``/data/.env`` the old behaviour is kept: project-local ``.env`` files
fill in anything the process environment does not already define.
"""
from __future__ import annotations
import os
from pathlib import Path

DATA_ENV_PATH = Path('/data/.env')


def load_env(project_dir: Path, cwd: Path | None = None, data_env: Path | None = None,
             environ: dict | None = None):
    """Populate ``environ`` (default ``os.environ``).

    Returns ``(files_loaded, sources)`` where ``sources`` maps each key coming
    from a file to the file it was taken from.
    """
    env = os.environ if environ is None else environ
    data_env = DATA_ENV_PATH if data_env is None else data_env
    cwd = Path.cwd() if cwd is None else cwd
    files_loaded: list[str] = []
    sources: dict[str, str] = {}
    try:
        from dotenv import dotenv_values
    except ImportError:
        return files_loaded, sources

    if data_env.is_file():
        files_loaded.append(str(data_env))
        for key, value in dotenv_values(data_env).items():
            text = '' if value is None else str(value).strip()
            if text:
                env[key] = text
                sources[key] = str(data_env)
            else:
                env.pop(key, None)  # present-but-empty in /data/.env == unset
        return files_loaded, sources

    merged: dict[str, str] = {}
    for candidate in dict.fromkeys([project_dir / '.env', cwd / '.env']):
        if candidate.is_file():
            files_loaded.append(str(candidate))
            for key, value in dotenv_values(candidate).items():
                if value is not None and str(value).strip():
                    merged[key] = str(value).strip()
                    sources[key] = str(candidate)
    for key, value in merged.items():
        env.setdefault(key, value)  # real process variables keep priority here
    return files_loaded, sources
