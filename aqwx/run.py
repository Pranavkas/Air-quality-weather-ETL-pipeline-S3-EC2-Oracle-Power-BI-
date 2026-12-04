
import argparse
import logging
from datetime import date, timedelta

import pandas as pd

from . import config, extract, load, quality, transform

log = logging.getLogger("aqwx")
ANOMALY_METRICS = ["pm2_5_mean", "pm10_mean", "cpcb_aqi", "temp_max_c"]


def _windows(mode, conn, source, history_start, end):
    if mode == "backfill":
        start = date.fromisoformat(history_start)
    else:
        default = date.fromisoformat(history_start)
        start = load.get_watermark(conn, source, default) - timedelta(days=config.OVERLAP_DAYS)
    months = 12 if source == "weather" else 1
    return list(extract.date_windows(start, end, months))


def _collect(source, cities, windows, fetch, to_daily, **kw):
    frames = []
    for city in cities:
        for start, end in windows:
            payload = fetch(city, start, end)
            extract.save_raw(payload, source, city["name"], start, end)
            frames.append(to_daily(payload, city["name"], **kw))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _load_source(conn, run_id, stage, source, df, counts):
    clean, rejects = quality.split_by_ranges(df)
    counts["read"] += len(df)
    counts["rejected"] += load.log_rejects(conn, run_id, source, rejects)
    counts["loaded"] += load.load_stage(conn, stage, clean)
    unknown = load.count_unknown_cities(conn, stage)
    if unknown:
        raise RuntimeError(f"{unknown} rows in {stage} have a city missing from dim_city")
    load.merge_fact(conn, stage)
    if len(clean):
        load.set_watermark(conn, source, clean["obs_date"].max().date())


def run(mode):
    conn = load.connect()
    run_id = load.start_run(conn, mode)
    counts = {"read": 0, "loaded": 0, "rejected": 0}
    try:
        today = date.today()
        load.seed_cities(conn, config.CITIES, config.TIMEZONE)
        names = [c["name"] for c in config.CITIES]

        if mode == "backfill":
            raw = pd.read_csv(config.CPCB_LOCAL_PATH)
            clean, rejects = transform.clean_cpcb(raw, names)
            counts["read"] += len(raw)
            counts["rejected"] += load.log_rejects(conn, run_id, "cpcb", rejects)
            counts["loaded"] += load.load_stage(conn, "stg_cpcb_daily", clean)
            load.merge_fact(conn, "stg_cpcb_daily")

        aq_windows = _windows(mode, conn, "air_quality", config.HISTORY_START_AQ, today)
        aq = _collect("air_quality", config.CITIES, aq_windows, extract.fetch_air_quality,
                      transform.aq_hourly_to_daily, last_day=today)
        _load_source(conn, run_id, "stg_aq_daily", "air_quality", aq, counts)

        wx_windows = _windows(mode, conn, "weather", config.HISTORY_START_WX,
                              today - timedelta(days=config.WX_LAG_DAYS))
        wx = _collect("weather", config.CITIES, wx_windows, extract.fetch_weather, transform.weather_to_daily)
        _load_source(conn, run_id, "stg_wx_daily", "weather", wx, counts)

        since = date.fromisoformat(config.HISTORY_START_WX) if mode == "backfill" else today - timedelta(days=120)
        fact = load.read_fact(conn, since)
        flags = quality.flag_anomalies(fact, ANOMALY_METRICS)
        load.replace_anomalies(conn, flags, since)

        load.finish_run(conn, run_id, "OK", counts["read"], counts["loaded"], counts["rejected"],
                        f"{len(flags)} anomaly flags")
    except Exception as exc:
        conn.rollback()
        load.finish_run(conn, run_id, "FAILED", counts["read"], counts["loaded"], counts["rejected"], str(exc))
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["backfill", "daily"])
    run(parser.parse_args().mode)
