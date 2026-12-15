from unittest.mock import patch
from core.chat_tools import execute_text_tool_calls

def test_text_call_executed_and_stripped():
    text = ("Маю все.<tool_call>record_screening_result<arg_key>company</arg_key>"
            "<arg_value>Airbnb</arg_value><arg_key>verdict</arg_key>"
            "<arg_value>спостерігати</arg_value></tool_call>")
    with patch("core.chat_tools._run", return_value="ok") as run:
        clean, executed = execute_text_tool_calls(text)
    assert executed == ["record_screening_result"]
    assert run.call_args[0][1]["company"] == "Airbnb"
    assert "tool_call" not in clean

def test_plain_text_untouched():
    clean, executed = execute_text_tool_calls("Звичайна відповідь.")
    assert clean == "Звичайна відповідь." and executed == []
