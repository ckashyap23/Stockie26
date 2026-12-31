"""One day's paper trades: open without the API key (read, and each open trade's Exit button), the rest locked."""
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


# --- NIFTY at entry / exit / now, and the 5-minute chart -------------------------------------------------

from datetime import datetime, timedelta, timezone

from technical_analysis_service import trade_viewer

UTC = timezone.utc
ENTRY = datetime(2026, 12, 31, 3, 57, tzinfo=UTC)  # 09:27 IST


def _quotes(prices, nifty0=25070.0):
    return [{"time": ENTRY + timedelta(minutes=5 * (i + 1)), "price": p, "nifty": nifty0 + i} for i, p in enumerate(prices)]


def _history_trades():
    open_ = _trade("2026-12-31", "NIFTY2711225050CE", "CALL", 300.0, None, None, 0, status="OPEN", target=480.0, stop=270.0)
    stopped = _trade("2026-12-31", "NIFTY2711225000PE", "PUT", 200.0, 150.0, -13000.0, 90.0,
                     selection="Variant: prev-day volume >= 50,000", target=280.0, stop=152.0)
    open_.update(signal_id=24, entry_underlying_price=25068.65, entry_time=ENTRY.isoformat(), exit_time=None,
                 exit_reason=None, current_price=410.0)
    stopped.update(signal_id=25, entry_underlying_price=25068.65, entry_time=ENTRY.isoformat(),
                   exit_time=(ENTRY + timedelta(minutes=25)).isoformat(), exit_reason="STOP_LOSS_HIT")
    return pd.DataFrame([open_, stopped])


HISTORY = {
    # target 380 / stop 240 at entry; hit at 385 -> 460 / 290, back below, hit 465 -> 540 / 380, then 410 now
    24: {"target_move": 80.0, "stop_move": 60.0, "ratchets": [
            {"time": ENTRY + timedelta(minutes=10), "price": 385.0, "target": 460.0, "stop": 290.0},
            {"time": ENTRY + timedelta(minutes=25), "price": 465.0, "target": 540.0, "stop": 380.0}],
         "quotes": _quotes([350, 385, 370, 455, 465, 410])},
    25: {"target_move": 80.0, "stop_move": 48.0, "ratchets": [], "quotes": _quotes([190, 175, 160, 151, 150, 140])},
}


@pytest.fixture
def history_client(monkeypatch):
    monkeypatch.delenv("TECHNICAL_ANALYSIS_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("TECHNICAL_ANALYSIS_API_KEY", "secret")
    monkeypatch.setattr(dashboard, "load_live_executed_trades", lambda: (_history_trades(), ""))
    seen = []
    monkeypatch.setattr(trade_viewer, "load_trade_history", lambda ids: seen.append(sorted(ids)) or HISTORY)
    client = create_app().test_client()
    client.seen = seen
    return client


def _card(page, symbol):
    return next(c for c in page.split('<details class="card">')[1:] if symbol in c.split("</summary>")[0])


def _labels(card):
    return [part.split("</dt>")[0] for part in card.split("<dt>")[1:]]


def test_open_trade_shows_entry_and_current_nifty_below_their_prices(history_client):
    page = history_client.get("/view/day/2026-12-31").get_data(as_text=True)
    assert history_client.seen == [[24, 25]]
    card = _card(page, "NIFTY2711225050CE")
    labels = _labels(card)
    assert labels[labels.index("Entry") + 1] == "Entry NIFTY"
    assert labels[labels.index("Current") + 1] == "Current NIFTY"
    assert "Exit NIFTY" not in labels
    assert "<dd>25,068.65</dd>" in card  # no change shown on the entry itself
    assert '<dd>25,075.00 <span class="chg pos">(+0.03%)</span></dd>' in card  # latest quote's NIFTY
    assert '<dd>410.00 <span class="chg pos">(+36.67%)</span></dd>' in card  # option vs entry 300


def test_closed_trade_shows_exit_nifty_at_the_exit_quote(history_client):
    card = _card(history_client.get("/view/day/2026-12-31").get_data(as_text=True), "NIFTY2711225000PE")
    labels = _labels(card)
    assert labels[labels.index("Exit") + 1] == "Exit NIFTY" and "Current NIFTY" not in labels
    assert '<dd>25,074.00 <span class="chg pos">(+0.02%)</span></dd>' in card  # the quote at the exit
    assert '<dd>150.00 <span class="chg neg">(-25.00%)</span></dd>' in card  # option vs entry 200


def test_chart_steps_the_target_and_stop_at_each_cascade_hit(history_client):
    card = _card(history_client.get("/view/day/2026-12-31").get_data(as_text=True), "NIFTY2711225050CE")
    chart = card.split('<svg class="chart"')[1].split("</svg>")[0]
    assert chart.count("<polyline") == 1  # a single price line
    target = chart.split('class="target" d="')[1].split('"')[0]
    assert target.count("V") == 2  # moved up twice
    assert chart.count('class="dot-hit"') == 2 and 'class="gap"' not in chart
    for label in ("T1 380", "SL1 240", "T2 460", "SL2 290", "T3 540", "SL3 380"):  # every level labelled
        assert f">{label}<" in chart
    grid = chart.count('class="grid"')
    assert 3 <= grid <= 4
    times = [t.split(">")[1].split("<")[0] for t in chart.split('class="axis ')[1:]]
    assert times[0] == "09:27" and times[1] == "09:57"  # entry and latest only: no 5-minute labels
    assert "Latest" in chart


def test_chart_marks_the_stop_exit(history_client):
    card = _card(history_client.get("/view/day/2026-12-31").get_data(as_text=True), "NIFTY2711225000PE")
    chart = card.split('<svg class="chart"')[1].split("</svg>")[0]
    assert 'class="dot-stop"' in chart and "SL hit" in chart and 'class="dot-hit"' not in chart
    assert chart.count(",") - chart.count("points") > 0
    points = chart.split('class="price" points="')[1].split('"')[0].split()
    assert len(points) == 1 + 5 + 1  # entry, the quotes up to the exit, the exit fill


def test_two_hour_marks_on_a_full_day():
    row = pd.Series({"_signal_id": 1, "Entry Time": ENTRY, "Entry": 300.0, "Status": "CLOSED",
                     "Exit Time": ENTRY + timedelta(hours=5, minutes=48), "Exit": 320.0, "Exit Reason": "EOD_FORCE_EXIT"})
    quotes = [{"time": ENTRY + timedelta(minutes=5 * i), "price": 300.0 + i, "nifty": None} for i in range(1, 70)]
    chart = trade_viewer._trade_chart(row, {1: {"target_move": None, "stop_move": None, "ratchets": [], "quotes": quotes}})
    times = [t.split(">")[1].split("<")[0] for t in chart.split('class="axis ')[1:]]
    assert times == ["09:27", "15:15", "12:00", "14:00"]  # 10:00 would overlap the entry label
    assert 'class="target"' not in chart and 'class="dot-exit"' in chart


def test_no_chart_without_quotes_and_no_history_means_no_nifty_rows(client):
    row = pd.Series({"_signal_id": 1, "Entry Time": ENTRY, "Entry": 300.0, "Status": "OPEN"})
    assert "No 5-minute price history" in trade_viewer._trade_chart(
        row, {1: {"target_move": 1.0, "stop_move": 1.0, "ratchets": [], "quotes": []}})
    page = client.get("/view/day/2026-12-28").get_data(as_text=True)
    assert "NIFTY</dt>" not in page and "<svg" not in page


def test_hover_readout_has_every_point_and_no_legend(history_client):
    import html as _html
    import json

    page = history_client.get("/view/day/2026-12-31").get_data(as_text=True)
    assert 'class="legend"' not in page and "<script>" in page
    card = _card(page, "NIFTY2711225050CE")
    pts = json.loads(_html.unescape(card.split('data-pts="')[1].split('"')[0]))
    assert len(pts) == 7  # entry + six 5-minute quotes
    assert pts[0][2:6] == ["09:27", "300.00", "25,068.65", "Entry"]
    assert pts[2][2:] == ["09:37", "385.00", "25,071.00", "T1 hit", "T1 380.00 \u00b7 SL1 240.00"]
    assert pts[-1][7 - 1] == "T3 540.00 \u00b7 SL3 380.00"
    stopped = json.loads(_html.unescape(_card(page, "NIFTY2711225000PE").split('data-pts="')[1].split('"')[0]))
    assert stopped[-1][2:] == ["09:52", "150.00", "25,074.00", "SL hit", "T1 280.00 \u00b7 SL1 152.00"]


def test_no_line_is_drawn_across_missing_snapshots_and_hits_sit_on_the_line():
    """31 Dec: entry 09:27, target hit 13:05 (bid 373.8), quotes only from 13:35."""
    entry = datetime(2026, 12, 31, 3, 57, tzinfo=UTC)
    row = pd.Series({"_signal_id": 1, "Entry Time": entry, "Entry": 286.55, "Status": "OPEN", "Entry NIFTY": 25068.65})
    hit = entry + timedelta(hours=3, minutes=38)
    quotes = [{"time": entry + timedelta(hours=4, minutes=8 + 5 * i), "price": 327.0 - i, "nifty": 25150.0}
              for i in range(6)]
    trade = {"target_move": 84.93, "stop_move": 84.93, "quotes": quotes,
             "ratchets": [{"time": hit, "price": 373.8, "target": 456.41, "stop": 278.06}]}
    chart = trade_viewer._trade_chart(row, {1: trade})
    assert chart.count('class="gap"') == 2  # entry -> hit, hit -> first quote
    assert "no snapshots" in chart
    solid = [p.split('"')[0].split() for p in chart.split('class="price" points="')[1:]]
    assert [len(run) for run in solid] == [6]  # only the real 5-minute run is a solid line
    hx, hy = chart.split('class="dot-hit" cx="')[1].split('"')[0], chart.split('class="dot-hit" cx="')[1].split('cy="')[1].split('"')[0]
    assert f'x2="{hx}" y2="{hy}"' in chart  # the gap line ends on the hit dot: it sits on the price line


def test_one_exit_button_for_the_day_while_a_trade_is_open(history_client):
    page = history_client.get("/view/day/2026-12-31").get_data(as_text=True)
    assert page.count("<form") == 1 and 'action="/view/day/2026-12-31/exit"' in page
    net_card = page.split('<div class="net">')[1].split("</div>", 2)[-1].split('<form')[0]
    between = page.split('<div class="net">')[1].split('<details class="card">')[0]
    assert "<form" in between and "<form" not in net_card  # its own row under the day card, on no card
    assert ">Exit day</button>" in between and "Exit the open trade now at the live bid?" in between
    assert "<form" not in page.split('<details class="card">', 1)[1]  # not on the trade cards


def test_no_exit_button_once_every_trade_is_closed(client):
    assert "<form" not in client.get("/view/day/2026-12-30").get_data(as_text=True)


def test_exit_button_closes_the_day_without_the_key_and_returns_to_it(history_client, monkeypatch):
    from technical_analysis_service.execution import paper

    calls = []
    monkeypatch.setattr(paper, "user_force_exit_day", lambda d: calls.append(d) or {
        "closed": [{"option": "NIFTY2710525450CE", "exit_price": 44.15},
                   {"option": "NIFTY2710525450PE", "exit_price": 389.65}], "failed": [], "reason": ""})
    response = history_client.post("/view/day/2026-12-31/exit")
    assert calls == [date(2026, 12, 31)] and response.status_code == 303
    assert response.headers["Location"].startswith("/view/day/2026-12-31?notice=")
    page = history_client.get(response.headers["Location"]).get_data(as_text=True)
    assert '<p class="notice">Exited NIFTY2710525450CE at 44.15, NIFTY2710525450PE at 389.65.</p>' in page


def test_exit_button_reports_a_failure(history_client, monkeypatch):
    from technical_analysis_service.execution import paper

    def fail(d):
        raise RuntimeError("Stale quote")

    monkeypatch.setattr(paper, "user_force_exit_day", fail)
    page = history_client.get(history_client.post("/view/day/2026-12-31/exit").headers["Location"]).get_data(as_text=True)
    assert "Could not exit, every trade is still open: Stale quote" in page
    monkeypatch.setattr(paper, "user_force_exit_day", lambda d: {
        "closed": [{"option": "A", "exit_price": 1.0}], "failed": [{"option": "B", "error": "db down"}], "reason": ""})
    page = history_client.get(history_client.post("/view/day/2026-12-31/exit").headers["Location"]).get_data(as_text=True)
    assert "Exited A at 1.00. Still open, try again: B (db down)." in page


def test_only_the_day_exit_path_takes_a_post_without_the_key(client):
    assert client.post("/view/day/2026-12-31/exit/extra").status_code == 401
    assert client.post("/view/day/latest/exit").status_code == 401
    assert client.post("/view/trade/24/exit").status_code == 401
    assert client.get("/view/day/2026-12-31/exit").status_code in (404, 405)
