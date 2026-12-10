# python -m pytest tests: the page's numbers checked against the model

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import config as c, dashboard, data, flows, netback, sql  # noqa: E402

NB = sql.query("SELECT * FROM netbacks")
DATES = dashboard.trade_dates(NB)
DATE = DATES[-1]
BEFORE = DATES[-2]
DEC = dashboard.decision(NB, DATE, BEFORE)
PREM = dashboard.premiums(NB, DATE, BEFORE)
REFRESHED = pd.Timestamp("2026-12-05 09:00", tz="UTC")
HTML = dashboard.page(NB, REFRESHED)


def test_stored_netbacks_are_the_model_s():
    fresh = netback.table()
    stored = NB[fresh.columns]
    fresh["duty_paid"] = fresh["duty_paid"].astype("boolean")
    pd.testing.assert_frame_equal(fresh.reset_index(drop=True), stored.reset_index(drop=True),
                                  check_exact=True)


def test_best_destination_and_lead():
    now = dashboard.grid(NB, DATE)
    for o, r in DEC.iterrows():
        ranked = now.loc[o].sort_values(ascending=False)
        assert r["best"] == ranked.index[0] and r["second"] == ranked.index[1]
        assert abs(r["lead"] - (ranked.iloc[0] - ranked.iloc[1])) < 1e-9


def test_best_since_is_the_first_date_of_the_current_run():
    for o, r in DEC.iterrows():
        run = DATES[DATES >= r["best_since"]]
        for d in run:
            assert dashboard.grid(NB, d).loc[o].idxmax() == r["best"]
        earlier = DATES[DATES < r["best_since"]]
        if len(earlier):
            assert dashboard.grid(NB, earlier[-1]).loc[o].idxmax() != r["best"]


def test_freight_shock_moves_each_netback_by_its_freight():
    # one dollar of freight costs one dollar, except in the Midwest where the duty takes t/(1+t)
    base = NB[NB["trade_date"] == DATE]
    p = dict(netback.DEFAULTS)
    p["freight_scale"] = 1.3
    dear = netback.table(p)
    dear = dear[dear["trade_date"] == DATE]
    for _, r in base.iterrows():
        o = r["origin"]
        d = r["destination"]
        t = 0
        if d == "midwest":
            t = data.dataset(o, d, r["variant"]).loc[DATE, "us_tariff"]
        expected = r["netback"] - 0.3 * r["freight_sea"] / (1 + t)
        new = dear[(dear["origin"] == o) & (dear["destination"] == d)]["netback"].iloc[0]
        assert abs(new - expected) < 1e-6


def test_tipping_points_are_the_model_s():
    ladder = netback.tipping(NB, DATE)
    for o, r in DEC.iterrows():
        assert r["midwest_quoted"] == ladder.loc[o, "midwest_quoted"]
        assert r["midwest_tipping"] == ladder.loc[o, "midwest_tipping"]


def test_cost_stack_adds_up():
    day_rows = NB[NB["trade_date"] == DATE]
    costs = day_rows[dashboard.COSTS].sum(axis=1)
    assert ((day_rows["premium"] - costs - day_rows["netback"]).abs() < 1e-6).all()


def test_flat_settles_are_counted_right():
    for _, r in PREM.iterrows():
        s = sql.query(f"SELECT trade_date, settle FROM futures WHERE contract = '{r['contract']}' "
                      f"AND trade_date <= TIMESTAMP '{DATE:%Y-%m-%d}' ORDER BY trade_date")
        run = s[s["trade_date"] >= r["flat_since"]]
        assert len(run) == r["flat_settles"] and run["settle"].nunique() == 1
        before = s[s["trade_date"] < r["flat_since"]]
        assert before.empty or before["settle"].iloc[-1] != run["settle"].iloc[0]


def test_marks_and_inversions_are_flagged():
    for _, r in PREM[PREM["flat_settles"] >= dashboard.FLAT_SETTLES].iterrows():
        assert f"{r['contract']} has settled at" in HTML
    paid = PREM[PREM["product"] == "EDP"].set_index("month")["settle"]
    unpaid = PREM[PREM["product"] == "AEP"].set_index("month")["settle"]
    for month in paid.index.intersection(unpaid.index):
        assert (paid[month] < unpaid[month]) == (f"Rotterdam {month:%b %Y}: duty-paid" in HTML)


def test_stale_portwatch_is_flagged():
    late = dashboard.freshness(DATE, pd.Timestamp("2027-06-01")).set_index("input")
    assert late.loc["Chokepoint transits", "stale"] and late.loc["CBAM certificate price", "stale"]


def test_flows_table_shows_the_agreement_counts():
    table = flows.agreement(netbacks=NB.copy())
    for k in (1, 2, 3):
        n = int(table[f"agree_{k}"].count())
        rate = 100 * table[f"agree_{k}"].sum() / n
        assert f"{rate:.0f}% <small>of {n}</small>" in HTML


def test_page_is_one_static_file():
    assert "<script" not in HTML and "<link" not in HTML
    assert not re.search(r'(src|href)="http', HTML)
    assert f"Primary aluminium netbacks, {dashboard.day(DATE)}" in HTML
    assert "Data refreshed 05 Dec 2026 09:00 UTC" in HTML and "python src/dashboard.py" in HTML
    for o in c.ORIGINS:
        assert dashboard.NAMES[o] in HTML


def test_routes_without_traffic_data_are_flagged():
    for route_key in dashboard.blind(NB, DATE):
        o, d = route_key.split()
        assert pd.isna(data.dataset(o, d, "direct").loc[DATE, "bab_el_mandeb"])
        assert f"{dashboard.NAMES[o]} {dashboard.NAMES[d]}" in HTML
