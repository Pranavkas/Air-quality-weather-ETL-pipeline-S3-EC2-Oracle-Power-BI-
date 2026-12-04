"""Export Oracle marts to CSVs in powerbi/data/ for offline Power BI reporting."""
import pathlib
import sys

import numpy as np
import pandas as pd

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aqwx import config, load  # noqa: F401  (config auto-loads .env)

OUT_DIR = ROOT / "powerbi" / "data"


def _query(conn, sql):
    with conn.cursor() as cur:
        cur.execute(sql)
        cols = [d[0].lower() for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)


def build_exports(dim_city, fact, anomaly):
    """Prepare the 4 Power BI DataFrames from raw table DataFrames."""
    fact = fact.copy()
    fact["obs_date"] = pd.to_datetime(fact["obs_date"])
    fact["month_start"] = fact["obs_date"].dt.to_period("M").dt.to_timestamp()
    fact["wet_day"] = pd.Series(
        np.where(fact["precip_mm"].notna(), (fact["precip_mm"] >= 1).astype(int), pd.NA),
        dtype="Int64",
    )

    anomaly = anomaly.copy()
    anomaly["obs_date"] = pd.to_datetime(anomaly["obs_date"])

    overlap = fact.dropna(subset=["cpcb_aqi", "pm2_5_mean"])
    rows = []
    for city, grp in overlap.groupby("city_name"):
        corr = grp["cpcb_aqi"].corr(grp["pm2_5_mean"]) if len(grp) >= 2 else np.nan
        rows.append({
            "city_name": city,
            "overlap_days": int(len(grp)),
            "cpcb_pm25_corr": round(float(corr), 4) if pd.notna(corr) else np.nan,
        })
    source_check = pd.DataFrame(rows, columns=["city_name", "overlap_days", "cpcb_pm25_corr"])
    return dim_city, fact, anomaly, source_check


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    conn = load.connect()
    try:
        dim_city = _query(
            conn,
            "SELECT city_id, city_name, latitude, longitude, tz_name FROM dim_city ORDER BY city_id",
        )
        fact = _query(
            conn,
            "SELECT f.city_id, c.city_name, f.obs_date, "
            "f.cpcb_aqi, f.cpcb_category, f.prominent_pollutant, f.cpcb_stations, "
            "f.pm2_5_mean, f.pm2_5_max, f.pm10_mean, f.no2_mean, f.o3_mean, "
            "f.us_aqi_mean, f.aq_obs_count, "
            "f.temp_max_c, f.temp_min_c, f.precip_mm, f.wind_max_kmh "
            "FROM fact_city_day f JOIN dim_city c ON c.city_id = f.city_id "
            "ORDER BY c.city_name, f.obs_date",
        )
        anomaly = _query(
            conn,
            "SELECT a.city_id, c.city_name, a.obs_date, a.metric, a.rule_name, "
            "a.metric_value, a.baseline, a.score, a.flagged_at "
            "FROM anomaly_flag a JOIN dim_city c ON c.city_id = a.city_id "
            "ORDER BY a.obs_date DESC, c.city_name",
        )
    finally:
        conn.close()

    dim_city, fact, anomaly, source_check = build_exports(dim_city, fact, anomaly)

    dim_city.to_csv(OUT_DIR / "dim_city.csv", index=False)
    fact.to_csv(OUT_DIR / "fact_city_day.csv", index=False, date_format="%Y-%m-%d")
    anomaly.to_csv(OUT_DIR / "anomaly_flag.csv", index=False, date_format="%Y-%m-%d")
    source_check.to_csv(OUT_DIR / "source_check.csv", index=False)

    print(f"Exported to {OUT_DIR}:")
    print(f"  dim_city.csv      : {len(dim_city)} rows")
    print(f"  fact_city_day.csv : {len(fact)} rows ({fact['obs_date'].min().date()} to {fact['obs_date'].max().date()})")
    print(f"  anomaly_flag.csv  : {len(anomaly)} rows")
    print(f"  source_check.csv  : {len(source_check)} rows")
    print(source_check.to_string(index=False))


if __name__ == "__main__":
    main()
