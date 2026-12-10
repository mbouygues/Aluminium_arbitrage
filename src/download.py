import io
import json
import os
import re
import subprocess
import sys
import time

import comtradeapicall as ct
import pandas as pd
from tvDatafeed import Interval, TvDatafeed

from src import config as c

CURL = ["curl", "-sS", "-L", "--retry", "3", "--max-time", "300"]
WESTMETALL = "https://www.westmetall.com/en/markdaten.php?action=table&field=LME_Al_cash&year="
FIRST_YEAR = 2008
ROW = (r'<td >(\d+\. \w+ \d{4})</td>\s*<td >(.*?)</td>\s*<td >(.*?)</td>\s*'
       r'<td class="last">(.*?)</td>')
FRED_SERIES = {"effr": "EFFR", "eurusd": "DEXUSEU"}
FRED_COLUMN = {"effr": "rate", "eurusd": "eurusd"}

FIRST_CONTRACT = "2016-01"
MONTHS_AHEAD = 4
BARS = 100

# Canada's exports from 2024 only, for Quebec's 2025 episode
COMTRADE = [{"reporter": 842, "flow": "M", "file": "comtrade_us_imports", "first": c.FLOWS_START},
            {"reporter": 392, "flow": "M", "file": "comtrade_japan_imports", "first": c.FLOWS_START},
            {"reporter": 124, "flow": "X", "file": "comtrade_canada_exports", "first": "2024-01"}]
AVAILABILITY = "https://comtradeapi.un.org/public/v1/getDA/C/M/HS?reporterCode="
COMEXT = ("https://ec.europa.eu/eurostat/api/comext/dissemination/sdmx/2.1/data/DS-045409/"
          "M.EU27_2020.IS+CA+AE+OM+IN+MY.7601.1.QUANTITY_IN_100KG?format=SDMX-CSV&startPeriod=")


def get(url):
    return subprocess.run(CURL + [url], capture_output=True, check=True).stdout


def save(new, path):
    """Append the new dates to the file; a date already on file keeps its first print."""
    if path.exists():
        old = pd.read_csv(path, index_col="date", parse_dates=True)
        again = new.reindex(old.index)
        changed = (again.notna() & (again != old)).any(axis=1)
        if changed.any():
            print(f"{path.stem}: {changed.sum()} dates differ from the file, first print kept")
        new = pd.concat([old, new[~new.index.isin(old.index)]])
    new = new.sort_index()
    new.to_csv(path, date_format="%Y-%m-%d")
    print(f"{path.stem}: {len(new)} dates to {new.index.max():%Y-%m-%d}")


def append(new, path, key):
    """Append the new months and the republished ones; nothing on file is rewritten."""
    if path.exists():
        old = pd.read_csv(path, dtype=str)
        seen = pd.MultiIndex.from_frame(old[key])
        new = new[~pd.MultiIndex.from_frame(new[key].astype(str)).isin(seen)]
    new.to_csv(path, mode="a", header=not path.exists(), index=False)
    print(f"{path.stem}: {len(new)} rows added")


def lme():
    """LME cash and three-month official prices, USD/t, and stock, t, from Westmetall."""
    path = c.DATA / "lme" / "aluminium.csv"
    first = int(pd.read_csv(path)["date"].max()[:4]) if path.exists() else FIRST_YEAR
    rows = []
    for year in range(first, pd.Timestamp.now().year + 1):
        rows += re.findall(ROW, get(WESTMETALL + str(year)).decode("utf-8", "ignore"))
        time.sleep(1)
    df = pd.DataFrame(rows, columns=["date", "cash", "three_month", "stock"])
    df["date"] = pd.to_datetime(df["date"], format="%d. %B %Y")
    df = df.set_index("date")
    for column in df:
        # "-" is empty
        df[column] = pd.to_numeric(df[column].str.replace(",", ""), errors="coerce")
    save(df, path)


def fred():
    """EFFR, % a year, and the dollar price of a euro."""
    for name in FRED_SERIES:
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={FRED_SERIES[name]}"
        df = pd.read_csv(io.BytesIO(get(url)), na_values=".")
        df.columns = ["date", FRED_COLUMN[name]]
        df["date"] = pd.to_datetime(df["date"])
        save(df.dropna().set_index("date"), c.DATA / "fred" / f"{name}.csv")


def premiums():
    """Daily settles of the premium futures, one file per contract; expired ones are not refetched."""
    os.environ["TZ"] = "UTC"  # tvDatafeed stamps in local time
    time.tzset()
    tv = TvDatafeed()
    now = pd.Timestamp.now().to_period("M")
    for symbol in list(c.PREMIUMS.values()) + [c.DUTY_UNPAID]:
        for month in pd.period_range(FIRST_CONTRACT, now + MONTHS_AHEAD, freq="M"):
            contract = f"{symbol}{c.MONTH_CODES[month.month - 1]}{month.year}"
            path = c.DATA / "premiums" / f"{contract}.csv"
            if path.exists() and month < now - 1:
                continue
            for _ in range(3):
                bars = tv.get_hist(symbol=contract, exchange="COMEX", interval=Interval.in_daily,
                                   n_bars=BARS)
                if bars is not None and not bars.empty:
                    break
            if bars is None or bars.empty:
                print(f"{contract}: nothing returned, skipped")
                continue
            # bars are stamped at the open, the evening before: +6h
            settle = bars[["close"]].rename(columns={"close": "settle"})
            settle.index = (settle.index + pd.Timedelta(hours=6)).normalize().rename("date")
            # today's bar may still be trading
            save(settle[settle.index < pd.Timestamp.now(tz="America/New_York").normalize()
                        .tz_localize(None)], path)


def comtrade():
    """Each reporter's HS 7601 trade with every partner, a month per call, with its release dates."""
    # a month on file in its latest release is skipped: a run the quota stops is finished later
    key = os.environ.get("COMTRADE_KEY")
    for item in COMTRADE:
        reporter = item["reporter"]
        flow = item["flow"]
        name = item["file"]
        first = item["first"]
        path = c.DATA / "flows" / f"{name}.csv"
        answer = json.loads(get(AVAILABILITY + str(reporter)))
        if "data" not in answer:  # out of quota
            print(f"{name}: stopped at the release dates, {answer.get('message')}")
            return
        releases = pd.DataFrame(answer["data"])
        releases = releases[releases["period"].astype(str) >= first.replace("-", "")]
        on_file = set()
        if path.exists():
            old = pd.read_csv(path, dtype=str)
            on_file = set(old["period"] + "|" + old["lastReleased"])
        for _, month in releases.sort_values("period").iterrows():
            if f"{month['period']}|{month['lastReleased']}" in on_file:
                continue
            args = dict(typeCode="C", freqCode="M", clCode="HS", period=str(month["period"]),
                        reporterCode=str(reporter), cmdCode="7601", flowCode=flow,
                        partnerCode=None, partner2Code=None, customsCode=None, motCode=None,
                        breakdownMode="classic", includeDesc=True)
            try:
                df = ct.getFinalData(key, **args) if key else ct.previewFinalData(**args)
            except RuntimeError as error:  # out of quota
                print(f"{name}: stopped at {month['period']}, {error}")
                return
            time.sleep(1)
            if df is None or df.empty:
                continue
            df = df[["period", "reporterCode", "flowCode", "partnerCode", "partnerDesc",
                     "cmdCode", "netWgt", "primaryValue"]].copy()
            df["firstReleased"] = month["firstReleased"]
            df["lastReleased"] = month["lastReleased"]
            df["downloaded"] = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M:%S")
            append(df, path, ["period", "partnerCode", "lastReleased"])


def comext():
    """EU-27 imports of HS 7601 from each origin, as Eurostat publishes them."""
    df = pd.read_csv(io.BytesIO(get(COMEXT + c.FLOWS_START)))
    df["downloaded"] = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M:%S")
    append(df, c.DATA / "flows" / "comext_eu_imports.csv", ["partner", "TIME_PERIOD", "OBS_VALUE"])

SOURCES = {"lme": lme, "fred": fred, "premiums": premiums, "comtrade": comtrade, "comext": comext}

if __name__ == "__main__":
    for folder in ("lme", "fred", "premiums", "flows"):
        (c.DATA / folder).mkdir(parents=True, exist_ok=True)
    for name in sys.argv[1:] or SOURCES:
        print(name)
        SOURCES[name]()
