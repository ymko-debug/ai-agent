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

from core.event_calendar import HEADER, supply_metrics, price_offsets
from datetime import date, timedelta

def test_supply_metrics_formulas():
    m = supply_metrics(303_000_000, 1_000_000_000, 150_000_000)
    assert abs(m["pct_of_float"] - 30.3) < 1e-9
    assert abs(m["days_of_volume"] - 2.02) < 1e-9
    assert supply_metrics(10)["pct_of_float"] == "нема даних"

def test_price_offsets_and_header():
    pts = [(date(2027,1,1)+timedelta(days=i), 100+i) for i in range(40)]
    o = price_offsets(pts, date(2027,1,11))
    assert o == {"minus5":105,"plus1":111,"plus5":115,"plus20":130}
    for f in ["Акцій розблоковано","% від вільного обігу","Дні обсягу торгів",
              "Тип власників","Ціна -5 днів","Ціна +20 днів"]:
        assert f in HEADER
