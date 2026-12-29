"""Session continuity: FIFO one-at-a-time queue + context after sleep."""
import threading
import time
from unittest.mock import patch

import core.prompt as prompt_mod
from core.session_continuity import (
    build_continuity_block,
    format_continuity_block,
    session_turn,
)


def test_tasks_run_one_at_a_time_in_arrival_order():
    order, active, peak = [], [], []

    def task(n):
        with session_turn("tg_test_fifo"):
            active.append(n)
            peak.append(len(active))
            time.sleep(0.05)
            order.append(n)
            active.remove(n)

    threads = []
    for n in range(4):
        t = threading.Thread(target=task, args=(n,))
        t.start()
        time.sleep(0.01)  # stagger so arrival order is defined
        threads.append(t)
    for t in threads:
        t.join(timeout=5)
    assert order == [0, 1, 2, 3]
    assert max(peak) == 1


def test_session_turn_reentrant_same_thread():
    with session_turn("tg_test_reentrant"):
        with session_turn("tg_test_reentrant"):
            pass  # handler wraps save+process, agent entry wraps again


def test_different_sessions_do_not_block_each_other():
    done = []
    with session_turn("tg_test_a"):
        t = threading.Thread(
            target=lambda: done.append(
                session_turn("tg_test_b").__enter__() or True))
        t.start()
        t.join(timeout=2)
    assert done == [True]


def test_format_block_names_last_tasks_and_forbids_amnesia():
    block = format_continuity_block([
        {"role": "user", "content": "перевір SPY і XLK",
         "timestamp": "29.12 13:10"},
        {"role": "assistant", "content": "Готово, працює."},
    ])
    assert "попередня сесія існує" in block
    assert "перевір SPY і XLK" in block
    assert "29.12 13:10" in block
    assert "Не кажи, що попередньої сесії не бачиш" in block


def test_format_block_empty_history_is_empty():
    assert format_continuity_block([]) == ""


def test_build_block_survives_db_failure():
    with patch("core.db.load_recent_messages",
               side_effect=RuntimeError("db down")):
        assert build_continuity_block("tg_x") == ""


def test_continuity_injected_into_system_prompt():
    with patch("core.memory.format_core_memory_for_prompt",
               return_value=""), \
         patch("core.memory.format_memory_by_namespace", return_value=""), \
         patch.object(prompt_mod, "get_session_summary", return_value=""), \
         patch.object(prompt_mod, "build_actions_list",
                      return_value="- none"), \
         patch("core.session_continuity.build_continuity_block",
               return_value="## Відновлення контексту\n- Руслана: завдання"):
        prompt = prompt_mod.build_system_prompt("tg_1", current_query="повтори")
    assert "Відновлення контексту" in prompt
    assert "Руслана: завдання" in prompt


def test_history_limit_raised():
    from core.config import HISTORY_LIMIT
    assert HISTORY_LIMIT >= 12
