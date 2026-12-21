from datetime import date
from core.event_calendar import EVENTS, due_reminders, reminder_text

EV = [{"date": "2027-01-05", "company": "Anthropic", "ticker": "ANT",
       "event": "Lock-up", "impact": "тиск вниз", "source": "424B4"}]

def test_reminds_two_and_one_day_before():
    assert due_reminders(date(2027, 1, 3), EV, set())[0]["days_left"] == 2
    assert due_reminders(date(2027, 1, 4), EV, set())[0]["days_left"] == 1

def test_no_spam_other_days_or_twice():
    assert due_reminders(date(2027, 1, 1), EV, set()) == []
    assert due_reminders(date(2027, 1, 5), EV, set()) == []
    sent = {"ANT|2027-01-05|2"}
    assert due_reminders(date(2027, 1, 3), EV, sent) == []

def test_seeded_ant_dates_and_text():
    dates = [e["date"] for e in EVENTS]
    assert "2027-01-05" in dates and "2027-02-02" in dates
    text = reminder_text(due_reminders(date(2027, 1, 3), EV, set()))
    assert "Anthropic" in text and "не рекомендація" in text
