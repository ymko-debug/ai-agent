"""Corrections journal + own notes must reach every system prompt."""
from unittest.mock import patch

import core.agent as agent_mod
import core.prompt as prompt_mod


def _prompt(rules):
    def fake_by_namespace(namespaces):
        if namespaces == ["corrections", "notes"]:
            return rules
        return ""

    with patch("core.memory.format_core_memory_for_prompt", return_value=""), \
         patch("core.memory.format_memory_by_namespace",
               side_effect=fake_by_namespace), \
         patch.object(prompt_mod, "get_session_summary", return_value=""), \
         patch.object(prompt_mod, "build_actions_list", return_value="- none"):
        return agent_mod.build_system_prompt("s1", current_query="привіт")


def test_corrections_and_notes_injected():
    rules = "[corrections]\n  rule1 = цифри тільки з financials\n[notes]\n  cookpad = NCAV 0.65"
    prompt = _prompt(rules)
    assert "Журнал поправок і мої нотатки" in prompt
    assert "цифри тільки з financials" in prompt
    assert "NCAV 0.65" in prompt


def test_no_rules_no_empty_section():
    prompt = _prompt("")
    assert "Журнал поправок і мої нотатки" not in prompt
