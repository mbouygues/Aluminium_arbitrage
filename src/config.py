from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
DB = DATA / "aluminium_arbitrage.duckdb"

MONTH_CODES = "FGHJKMNQUVXZ"  # AUPZ2026 = December 2026

# first month all four premiums trade (EDP starts 13 Mar 2016)
SAMPLE_START = "2016-04-01"
FLOWS_START = "2016-01"

# publication times, local clock, converted to UTC
CLOSE_TZ = {"cash": "Europe/London", "three_month": "Europe/London",
            "rate": "America/New_York", "eurusd": "America/New_York",
            "AUP": "America/New_York", "EDP": "America/New_York",
            "AEP": "America/New_York", "MJP": "America/New_York"}
CLOSE_TIME = {"cash": "13:30:00", "three_month": "13:30:00",
              "rate": "09:00:00",      # next business day
              "eurusd": "16:15:00",    # H.10, weekly, Monday
              "AUP": "13:30:00", "EDP": "13:30:00", "AEP": "13:30:00", "MJP": "13:30:00"}

# each row is anchored at the NY close
ASOF_TZ = "America/New_York"
ASOF_TIME = "17:00:00"

TOLERANCE = "5D"

# LME prompts: cash T+2, three months same day, LME Trading Regulation 8
CASH_DAYS = 2
PROMPT_MONTHS = 3
# LME notice 26/231
HOLIDAYS_AHEAD = ["2026-12-25", "2026-12-28", "2027-01-01", "2027-03-26", "2027-03-29",
                  "2027-05-03", "2027-05-31", "2027-08-30", "2027-12-27", "2027-12-28"]

# CME premium futures, contract of the arrival month
PREMIUMS = {"midwest": "AUP",    # Platts, duty-paid, USD/lb
            "rotterdam": "EDP",  # Fastmarkets, duty-paid, USD/t
            "japan": "MJP"}      # Platts, CIF, USD/t
DUTY_UNPAID = "AEP"              # Fastmarkets, duty-unpaid, USD/t
LB_PER_T = 2204.62262

# Glencore's c.5% funding cost (2 Oct 2026) minus EFFR 3.88%
FUNDING_SPREAD = 0.011
# IUMI cargo premiums / WTO goods trade, 2025: 0.092%
INSURANCE_RATE = 0.001

# cbam: default emissions tCO2e/t, IR (EU) 2025/2621 as corrected by 2026/1740; eu_free: EEA or CETA
ORIGINS = {
    "quebec": {"lon": -66.361, "lat": 50.203, "tariff": "canada", "eu_free": True, "cbam": 1.960,
               "partners": {"CA": 124}},       # Sept-Iles
    "iceland": {"lon": -21.789, "lat": 64.351, "tariff": "other", "eu_free": True, "cbam": 0.0,
                "partners": {"IS": 352}},      # Grundartangi
    "gulf": {"lon": 56.347, "lat": 25.362, "tariff": "uae", "eu_free": False, "cbam": 1.870,
             "partners": {"AE": 784, "OM": 512}},  # Khor Fakkan
    "india": {"lon": 86.667, "lat": 20.250, "tariff": "other", "eu_free": False, "cbam": 1.870,
              "partners": {"IN": 699}},        # Paradip
    "malaysia": {"lon": 113.030, "lat": 3.175, "tariff": "other", "eu_free": False, "cbam": 1.700,
                 "partners": {"MY": 458}},     # Bintulu
}
PORTS = {"baltimore": {"lon": -76.596, "lat": 39.281},
         "new_orleans": {"lon": -90.063, "lat": 29.950},
         "rotterdam": {"lon": 4.442, "lat": 51.904},
         "yokohama": {"lon": 139.635, "lat": 35.458},
         "shanghai": {"lon": 121.90, "lat": 30.60}}  # Yangshan
DESTINATIONS = {"midwest": ["baltimore", "new_orleans"],
                "rotterdam": ["rotterdam"],
                "japan": ["yokohama"]}
OPEN_SEA = ["northwest"]  # no Northwest Passage
CAPE_RESTRICTIONS = ["northwest", "suez", "babalmandab"]

SPEED_KNOTS = 14
PORT_DAYS = 10
# assumed
QUEBEC_LAND_USD = 80
QUEBEC_LAND_DAYS = 7
US_PORT_LAND_USD = 40
US_PORT_LAND_DAYS = 10
HANDLING_ROTTERDAM = 20  # USD/t, assumed

# Drewry WCI Shanghai-Rotterdam, per mile round the Cape, held flat
WCI_USD_PER_BOX = 3504
WCI_DATE = "2026-11-12"
WCI_FROM = "shanghai"
WCI_TO = "rotterdam"
TONNES_PER_BOX = 22.5
TEU_PER_BOX = 2  # war surcharges are quoted per TEU, the WCI per 40-foot box

# detour when Bab el-Mandeb container transits < 50% of 2019 (PortWatch)
CAPE_THRESHOLD = 0.5
TRANSITS = "n_container"
PASSAGES = {"suez": "Suez Canal", "babalmandab": "Bab el-Mandeb Strait",
            "malacca": "Malacca Strait", "panama": "Panama Canal",
            "gibraltar": "Gibraltar Strait", "south_africa": "Cape of Good Hope"}
# released Tuesdays 9:00 NY, week to the Sunday before
PORTWATCH_TZ = "America/New_York"
PORTWATCH_TIME = "09:00:00"
PORTWATCH_TOLERANCE = "14D"

COMEXT_LAG_DAYS = 46  # Sep 2026 was out on 13 Nov
EU27 = [40, 56, 100, 191, 196, 203, 208, 233, 246, 251, 276, 300, 348, 372, 381, 428, 440, 442,
        470, 528, 616, 620, 642, 703, 705, 724, 752]

# US 232 on customs value, freight excluded (19 U.S.C. 1401a); EU 3% on CN 7601 10 00
EU_DUTY = 0.03

# certificates = emissions x (1 + markup) - benchmark x factor
CBAM_MARKUP = {2026: 0.10, 2027: 0.20, 2028: 0.30}  # IR (EU) 2025/2621
CBAM_FACTOR = {2026: 0.975, 2027: 0.95, 2028: 0.90, 2029: 0.775, 2030: 0.515, 2031: 0.39,
               2032: 0.265, 2033: 0.14}  # Directive 2003/87/EC art. 10a
CBAM_BENCHMARK = 1.423  # IR (EU) 2025/2620, tCO2e/t
CBAM_TOLERANCE = "100D"  # quarterly price

# bulk voyage charter, Supramax-like terms, assumed
CARGO_T = 30_000
LOAD_RATE = 5_000       # t/day
DISCHARGE_RATE = 4_000  # t/day
TURN_HOURS = 12
DEMURRAGE_USD = 20_000  # Baltic Supramax ~23,000/day, Nov 2026
DESPATCH_USD = 10_000
