
import re

import numpy as np
import pandas as pd

WX_RENAME = {
    "temperature_2m_max": "temp_max_c",
    "temperature_2m_min": "temp_min_c",
    "precipitation_sum": "precip_mm",
    "wind_speed_10m_max": "wind_max_kmh",
}

EXPECTED_UNITS = {
    "temperature_2m_max": "°C",
    "temperature_2m_min": "°C",
    "precipitation_sum": "mm",
    "wind_speed_10m_max": "km/h",
}
CPCB_ALIASES = {
    "date": "obs_date", "city": "city",
    "no_stations": "stations", "stations": "stations",
    "air_quality": "aqi_category", "aqi_category": "aqi_category",
    "index_value": "aqi", "aqi": "aqi",
    "prominent_pollutant": "prominent_pollutant",
}
CPCB_REQUIRED = ["obs_date", "city", "aqi"]


def aq_hourly_to_daily(payload, city_name, last_day=None):
    """Hourly air quality series -> one row per local day, with an observation count."""
    df = pd.DataFrame(payload["hourly"])
    df["obs_date"] = pd.to_datetime(df.pop("time")).dt.normalize()
    grp = df.groupby("obs_date")
    out = grp.mean(numeric_only=True).rename(columns=lambda c: f"{c}_mean")
    out = out.rename(columns={"nitrogen_dioxide_mean": "no2_mean", "ozone_mean": "o3_mean"})
    out["pm2_5_max"] = grp["pm2_5"].max()
    out["aq_obs_count"] = grp["pm2_5"].count()
    out = out.reset_index()
    if last_day is not None:
        out = out[out["obs_date"] <= pd.Timestamp(last_day)]
    out.insert(0, "city", city_name)
    return out.reset_index(drop=True)


def weather_to_daily(payload, city_name):
    """Daily weather variables -> pipeline column names. Stops if the units are not what we expect."""
    units = payload.get("daily_units", {})
    wrong = {v: units.get(v) for v, u in EXPECTED_UNITS.items() if units.get(v) != u}
    if wrong:
        raise ValueError(f"unexpected units {wrong}; expected {EXPECTED_UNITS}")
    df = pd.DataFrame(payload["daily"])
    df["obs_date"] = pd.to_datetime(df.pop("time")).dt.normalize()
    df = df.rename(columns=WX_RENAME)
    df.insert(0, "city", city_name)
    return df[["city", "obs_date", *WX_RENAME.values()]]


def _header(name):
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def clean_cpcb(raw, cities):
    """Clean the Zenodo CSV. Returns (clean, rejects); every reject carries a reason."""
    df = raw.rename(columns={c: CPCB_ALIASES.get(_header(c), _header(c)) for c in raw.columns}).copy()
    missing = [c for c in CPCB_REQUIRED if c not in df.columns]
    if missing:
        raise ValueError(f"CSV is missing required columns {missing}; found {list(raw.columns)}")
    for optional in ("aqi_category", "prominent_pollutant", "stations"):
        if optional not in df.columns:
            df[optional] = np.nan
    df["obs_date"] = pd.to_datetime(df["obs_date"], errors="coerce")
    df["aqi"] = pd.to_numeric(df["aqi"], errors="coerce")
    df["stations"] = pd.to_numeric(df["stations"], errors="coerce")
    df["city"] = df["city"].astype(str).str.strip()
    df = df[df["city"].isin(cities)].copy()

    bad_date = df["obs_date"].isna()
    bad_aqi = df["aqi"].isna()
    out_of_range = df["aqi"].notna() & ~df["aqi"].between(0, 500)
    duplicate = df.duplicated(["city", "obs_date"], keep="first") & ~bad_date
    reason = np.select(
        [bad_date, bad_aqi, out_of_range, duplicate],
        ["missing or invalid date", "missing or invalid AQI", "AQI outside 0-500", "duplicate city and date"],
        default="",
    )
    rejects = df.loc[reason != ""].copy()
    rejects["reason"] = reason[reason != ""]
    clean = df.loc[reason == ""].copy()
    clean["aqi_category"] = clean["aqi_category"].astype("string").str.strip().str.title()
    clean["prominent_pollutant"] = (
        clean["prominent_pollutant"].astype("string").str.strip().str.upper().replace({"OZONE": "O3"})
    )
    clean = clean.rename(columns={
        "aqi": "cpcb_aqi", "aqi_category": "cpcb_category", "stations": "cpcb_stations",
    })
    cols = ["city", "obs_date", "cpcb_aqi", "cpcb_category", "prominent_pollutant", "cpcb_stations"]
    return clean[cols].reset_index(drop=True), rejects.reset_index(drop=True)
