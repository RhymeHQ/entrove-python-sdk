"""The environment: `.env` loading, plain error lines for what a person may hit, and keeping keys out of them."""

from __future__ import annotations

import os
from pathlib import Path


class Unsupported(Exception):
    """The bench can't run this toolset as asked (no such toolset, agent or dataset, a provider or region it can't
    build, real writes)."""


def load_env(env: str | None = None, root: Path | None = None) -> None:
    """Load `.env.<env>` (when given) and then `.env` from the working directory, neither overriding: the shell wins
    over `.env.<env>`, which wins over `.env`. Call it once, before `runtime`."""
    from dotenv import load_dotenv

    root = root or Path.cwd()
    if env:
        path = root / f".env.{env}"
        if not path.exists():
            raise Unsupported(f"--env {env}: {path} not found")
        load_dotenv(path, override=False)
    load_dotenv(root / ".env", override=False)


KEY_ENVS: set[str] = set()  # the agents' `key_env`s, whatever their names: `runtime` adds each one it opens


def _secrets() -> list[str]:
    """The values of the environment's keys: every variable whose name ends in KEY, TOKEN or SECRET, and each
    agent's `key_env`."""
    names = ("KEY", "TOKEN", "SECRET")
    return [v for k, v in os.environ.items() if (k.upper().endswith(names) or k in KEY_ENVS) and len(v) >= 8]


def scrub(text: str) -> str:
    """`text` with every key from the environment replaced by `[key]`."""
    for secret in _secrets():
        text = text.replace(secret, "[key]")
    return text


def describe_error(e: BaseException) -> str:
    """One plain line for an error a person may hit: never a stack trace or a key."""
    from pydantic_ai.exceptions import ModelHTTPError

    from entrove import APIConnectionError, AuthenticationError, PermissionDeniedError

    name = type(e).__name__
    if isinstance(e, KeyError) and str(e).strip("'").isupper():
        return f"{str(e).strip(chr(39))} is not set: add it to .env or the shell"
    if isinstance(e, Unsupported):
        return scrub(str(e))
    if isinstance(e, PermissionDeniedError):
        return "the agent key was refused (403): it needs both scopes, activities:write and workflows:read"
    if isinstance(e, AuthenticationError):
        return "the agent key is not valid for this Entrove (401): check the agent's key and ENTROVE_BASE_URL"
    if isinstance(e, APIConnectionError):
        return f"cannot reach Entrove at {os.environ.get('ENTROVE_BASE_URL', '?')}"
    if isinstance(e, ModelHTTPError):
        return f"model error ({e.status_code}) for {e.model_name}"
    if name == "FallbackExceptionGroup":
        return "every model failed: try again, or set another <TOOLSET>_LOOP_MODEL"
    if name == "FinishRejected":
        return f"Entrove rejected the activity ({e})"
    return name
