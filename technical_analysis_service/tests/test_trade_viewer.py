"""Read-only page of one day's paper trades: open without the API key, GET only, everything else locked."""
from datetime import date

import pandas as pd
import pytest

from technical_analysis_service import dashboard
from technical_analysis_service.app import create_app
from technical_analysis_service.scripts.daily_NIFTY import daily_morning_email as morning
from technical_analysis_service.trade_viewer import day_net_pnl


def _trade(day, symbol, direction, entry, exit_, gross, charges, selection="Production", status="CLOSED",
           strategy="DowntrendBounceCall", target=None, stop=None):
    return {"paper_trade_date": day, "trade_status": status, "selection": selection, "direction": direction,
            "prediction_strategy": strategy, "option_symbol": symbol, "quantity": 260, "lot_count": 4,
            "entry_price": entry, "exit_price": exit_, "current_price": exit_, "target_1_price": target,
            "stop_loss_price": stop, "entry_time": f"{day} 03:57:36+00:00", "exit_time": f"{day} 09:40:16+00:00",
            "exit_reason": "EOD_FORCE_EXIT", "gross_pnl": gross, "total_charges": charges}


TRADES = pd.DataFrame([
    # 30 Dec: a straddle, both legs production
    _trade("2026-12-30", "NIFTY2710525450CE", "STRADDLE", 195.8, 44.15, -39429.0, 92.65, strategy="BigDayStraddle"),
    _trade("2026-12-30", "NIFTY2710525450PE", "STRADDLE", 120.0, 389.65, 70109.0, 255.87, strategy="BigDayStraddle"),
    # 28 Dec: production and the variant, the variant did better
    _trade("2026-12-28", "NIFTY2711925150CE", "CALL", 444.45, 501.25, 11076.0, 274.35, target=534.23, stop=354.67),
    _trade("2026-12-28", "NIFTY2711225000CE", "CALL", 455.6, 541.35, 16721.25, 290.28,
           selection="Variant: prev-day volume >= 50,000", target=656.94, stop=445.53),
])


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("TECHNICAL_ANALYSIS_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("TECHNICAL_ANALYSIS_API_KEY", "secret")
    monkeypatch.setattr(dashboard, "load_live_executed_trades", lambda: (TRADES.copy(), ""))
    return create_app().test_client()


def test_straddle_day_shows_both_legs_and_their_combined_net(client):
    response = client.get("/view/day/2026-12-30")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert 'name="viewport"' in page and response.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert "NIFTY2710525450CE" in page and "NIFTY2710525450PE" in page
    assert "NIFTY2711925150CE" not in page  # other days are left out
    assert "&#8377;30,331" in page  # 69,853 - 39,522
    assert "(variant)" not in page and "Variant</span>" not in page
    assert "2026-12-30 09:27:36 IST" in page and "<form" not in page


def test_variant_day_headline_is_the_better_of_the_two():
    shown = dashboard.prepare_trades_ui_dataframe(TRADES[TRADES.paper_trade_date == "2026-12-28"])
    day = day_net_pnl(shown)
    assert day["source"] == "variant" and round(day["headline"]) == 16431  # production made 10,802


def test_variant_day_page_tags_the_variant_trade(client):
    page = client.get("/view/day/2026-12-28").get_data(as_text=True)
    assert "&#8377;16,431" in page and "(variant)" in page
    day_card = page.split('<div class="net">')[1].split('<details')[0]
    assert "10,802" not in day_card and "trades" not in day_card  # no comparison or count on the day card
    assert page.count('class="tag">Variant<') == 1
    assert page.index("NIFTY2711925150CE") < page.index("NIFTY2711225000CE")  # production first


def test_empty_day_bad_date_and_today_redirect(client):
    assert "No paper trades on this date" in client.get("/view/day/2026-12-25").get_data(as_text=True)
    assert client.get("/view/day/not-a-date").status_code == 404
    home = client.get("/view")
    assert home.status_code == 302 and "/view/day/" in home.headers["Location"]


def test_every_other_page_still_needs_the_key(client):
    assert client.get("/trades").status_code == 401
    assert client.get("/production").status_code == 401
    assert client.post("/view/day/2026-12-30").status_code == 401
    assert client.get("/viewer-not-a-view").status_code == 401
    assert client.get("/trades", headers={"Authorization": "Bearer secret"}).status_code != 401


def _summary(direction):
    return {"signal_date": "2026-12-29", "direction": direction, "strength_score": 1.0, "news_score": 0.1,
            "option_instrument": "NIFTY2710525450CE"}


def test_email_links_to_the_day_page_on_trade_days():
    _, text, page = morning.build_message(date(2026, 12, 30), "NIFTY", _summary("CALL"), [], "",
                                          view_url="https://stockie.up.railway.app/")
    assert "View trades: https://stockie.up.railway.app/view/day/2026-12-30" in text
    assert '<a href="https://stockie.up.railway.app/view/day/2026-12-30">' in page


def test_email_has_no_link_on_no_trade_days_or_without_the_url():
    _, text, _ = morning.build_message(date(2026, 12, 30), "NIFTY", _summary("NO_POSITION"), [], "",
                                       view_url="https://stockie.up.railway.app")
    assert "/view/day" not in text
    _, text, _ = morning.build_message(date(2026, 12, 30), "NIFTY", _summary("CALL"), [], "", view_url=None)
    assert "/view/day" not in text


def test_email_links_on_straddle_days():
    legs = [{"prediction_strategy": "BigDayStraddle", "strategy_leg": leg, "trade_status": "OPEN",
             "option_symbol": f"NIFTY2710525450{t}"} for leg, t in (("CALL", "CE"), ("PUT", "PE"))]
    subject, text, _ = morning.build_message(date(2026, 12, 30), "NIFTY", _summary("NO_POSITION"), legs, "",
                                             view_url="https://stockie.up.railway.app")
    assert "STRADDLE" in subject and "/view/day/2026-12-30" in text


def test_cards_are_collapsed_with_option_and_net_and_status_is_on_the_day_card(client):
    page = client.get("/view/day/2026-12-30").get_data(as_text=True)
    assert page.count('<details class="card">') == 2 and "<details open" not in page
    summaries = page.split("<summary>")[1:]
    assert "NIFTY2710525450CE" in summaries[0] and "-&#8377;39,522" in summaries[0].split("</summary>")[0]
    assert "&#8377;69,853" in summaries[1].split("</summary>")[0]
    assert page.count('class="status closed">Closed<') == 1  # once, on the day card
    assert '<dt>Status</dt>' not in page


def test_card_fields_are_in_the_agreed_order(client):
    page = client.get("/view/day/2026-12-28").get_data(as_text=True)
    card = page.split('<details class="card">')[1]
    labels = [part.split("</dt>")[0] for part in card.split("<dt>")[1:]]
    assert labels == ["Direction", "Prediction Strategy", "Qty", "Lots", "Entry", "Entry Time", "Exit",
                      "Exit Time", "Exit Reason", "Target", "Stop", "Gross P&amp;L", "Charges"]
