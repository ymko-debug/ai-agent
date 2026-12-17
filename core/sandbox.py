"""core/sandbox.py — run_in_sandbox tool: isolated E2B code execution.

Security contract (agreed with Ruslana, 16-17 Dec 2026):
- E2B_API_KEY is read only here, on the Render side, to create the sandbox.
  It is NEVER forwarded into the sandbox environment.
- No environment variables of any kind are forwarded: neither Sandbox.create
  nor run_code receives an ``envs`` argument, so no Telegram/Google/EDINET/
  model keys can leak into executed code.
- Internet access inside the sandbox is disabled; the sandbox is for
  reproducing errors, testing fixes and calculations on data passed in
  the code itself. It has no access to the sheet, Telegram or any keys.
- Hard limits: execution timeout (default/max 60s), short sandbox lifetime
  (120s), code size and output truncation.
- The sandbox is always killed in a finally block, even on error/timeout.
- Missing key or missing SDK returns an honest "tool unavailable" message,
  never a crash.

E2B Python SDK (e2b-code-interpreter): ``Sandbox.create(timeout=..., api_key=...)``,
``sbx.run_code(code, timeout=...)`` returning an Execution with
``logs.stdout``/``logs.stderr``/``text``/``error.traceback``, ``sbx.kill()``.
Docs: https://docs.e2b.dev/sdk-reference/code-interpreter-python-sdk/v2.11.9/code_interpreter
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

EXECUTION_TIMEOUT_SECONDS = 60
SANDBOX_LIFETIME_SECONDS = 120
MAX_CODE_CHARS = 20_000
MAX_OUTPUT_CHARS = 8_000

UNAVAILABLE_NO_KEY = (
    "Пісочниця недоступна: у Render не задано E2B_API_KEY. "
    "Код не запускався. Скажи Руслані чесно, що інструмент ще не підключено."
)
UNAVAILABLE_NO_SDK = (
    "Пісочниця недоступна: пакет e2b-code-interpreter не встановлено. "
    "Код не запускався."
)


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [вивід обрізано: показано {limit} з {len(text)} символів]"


def _format_execution(execution) -> str:
    parts: list[str] = []
    logs = getattr(execution, "logs", None)
    stdout = "".join(getattr(logs, "stdout", None) or [])
    stderr = "".join(getattr(logs, "stderr", None) or [])
    if stdout:
        parts.append("STDOUT:\n" + stdout.rstrip("\n"))
    if stderr:
        parts.append("STDERR:\n" + stderr.rstrip("\n"))
    text = getattr(execution, "text", None)
    if text:
        parts.append("РЕЗУЛЬТАТ:\n" + str(text))
    error = getattr(execution, "error", None)
    if error:
        traceback = getattr(error, "traceback", None) or str(error)
        parts.append("ПОМИЛКА В КОДІ:\n" + str(traceback).rstrip("\n"))
    if not parts:
        return "Код виконано без виводу."
    return _truncate("\n\n".join(parts))


def run_in_sandbox(code: str, timeout_seconds: int | None = None) -> str:
    """Run Python code in a fresh, isolated E2B sandbox; return its output.

    One call = one new sandbox, killed immediately after. No state is kept
    between calls, no env vars or secrets are passed in, no internet.
    """
    code = str(code or "")
    if not code.strip():
        return "Пісочниця: порожній код, нічого запускати."
    if len(code) > MAX_CODE_CHARS:
        return (f"Пісочниця: код завеликий ({len(code)} символів, "
                f"ліміт {MAX_CODE_CHARS}). Скороти і повтори.")

    api_key = os.getenv("E2B_API_KEY", "").strip()
    if not api_key:
        return UNAVAILABLE_NO_KEY

    try:
        timeout = int(timeout_seconds) if timeout_seconds else EXECUTION_TIMEOUT_SECONDS
    except (TypeError, ValueError):
        timeout = EXECUTION_TIMEOUT_SECONDS
    timeout = max(5, min(timeout, EXECUTION_TIMEOUT_SECONDS))

    try:
        from e2b_code_interpreter import Sandbox
    except ImportError:
        logger.warning("e2b_code_interpreter is not installed")
        return UNAVAILABLE_NO_SDK

    sandbox = None
    try:
        # api_key authenticates us to E2B from the Render side only.
        # Deliberately NO envs= argument: nothing from our environment
        # is forwarded into the sandbox.
        sandbox = Sandbox.create(
            timeout=SANDBOX_LIFETIME_SECONDS,
            api_key=api_key,
            allow_internet_access=False,
        )
        # Deliberately NO envs= argument here either.
        execution = sandbox.run_code(code, timeout=timeout)
        return _format_execution(execution)
    except TimeoutError:
        return (f"Пісочниця: код не вклався у {timeout} с і був зупинений. "
                "Скороти код або розбий на менші кроки.")
    except Exception as exc:  # SDK/network/API errors: honest, no crash
        logger.exception("sandbox run failed")
        name = type(exc).__name__
        if "timeout" in name.lower() or "timeout" in str(exc).lower():
            return (f"Пісочниця: код не вклався у {timeout} с і був зупинений. "
                    "Скороти код або розбий на менші кроки.")
        return _truncate(
            f"Пісочниця не спрацювала ({name}: {exc}). Код не виконано, "
            "скажи Руслані чесно.")
    finally:
        if sandbox is not None:
            try:
                sandbox.kill()
            except Exception:
                logger.warning("sandbox kill failed", exc_info=True)
