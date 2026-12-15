from unittest.mock import patch
from core.corrections import handle_correction_command

def test_add_correction():
    with patch("core.db.update_core_memory") as upd:
        r = handle_correction_command("поправка: ціни показуй з датою")
    assert upd.called and "ціни показуй з датою" in r["answer"]

def test_list_corrections():
    rows = [{"value": "правило одне"}, {"value": "правило два"}]
    with patch("core.db.get_core_memory", return_value=rows):
        r = handle_correction_command("журнал поправок")
    assert "правило одне" in r["answer"] and "правило два" in r["answer"]

def test_not_a_command():
    assert handle_correction_command("перевір ціни") is None
