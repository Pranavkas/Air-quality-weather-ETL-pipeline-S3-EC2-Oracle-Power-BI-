from datetime import date

import numpy as np
import pandas as pd
import pytest
import requests

from aqwx import config, extract, load, quality, transform



def aq_payload(start="2024-03-01", days=3, per_day=24, bad_pm=None):
    times = pd.date_range(start, periods=days * per_day, freq="h")
    pm = np.arange(len(times), dtype=float)
    if bad_pm is not None:
        pm[bad_pm] = np.nan
    return {"hourly": {
        "time": [t.strftime("%Y-%m-%dT%H:%M") for t in times],
        "pm2_5": pm.tolist(), "pm10": (pm * 2).tolist(),
        "nitrogen_dioxide": [10.0] * len(times), "ozone": [20.0] * len(times), "us_aqi": [50.0] * len(times),
    }}


def wx_payload(units=None):
    return {
        "daily_units": units or {"temperature_2m_max": "°C", "temperature_2m_min": "°C",
                                 "precipitation_sum": "mm", "wind_speed_10m_max": "km/h"},
        "daily": {"time": ["2024-03-01", "2024-03-02"], "temperature_2m_max": [35.1, 36.0],
                  "temperature_2m_min": [21.0, 22.5], "precipitation_sum": [0.0, 4.2],
                  "wind_speed_10m_max": [18.0, 22.0]},
    }


class FakeResp:
    def __init__(self, status, body=None):
        self.status_code, self._body, self.text = status, body or {}, str(body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, statuses):
        self.statuses, self.calls = list(statuses), 0

    def get(self, url, params=None, timeout=None):
        self.calls += 1
        status = self.statuses.pop(0)
        if status == "timeout":
            raise requests.Timeout("slow")
        return FakeResp(status, {"ok": True})


# ---- extract -------------------------------
def test_retry_then_success(monkeypatch):
    monkeypatch.setattr(extract.time, "sleep", lambda s: None)
    s = FakeSession([429, "timeout", 503, 200])
    assert extract.get_json("u", {}, session=s) == {"ok": True}
    assert s.calls == 4


def test_bad_request_is_not_retried(monkeypatch):
    monkeypatch.setattr(extract.time, "sleep", lambda s: None)
    s = FakeSession([400, 200])
    with pytest.raises(extract.ApiError):
        extract.get_json("u", {}, session=s)
    assert s.calls == 1


def test_gives_up_after_retries(monkeypatch):
    monkeypatch.setattr(extract.time, "sleep", lambda s: None)
    s = FakeSession([429] *  5)
    with pytest.raises(extract.ApiError):
        extract.get_json("u", {}, retries=5, session=s)
    assert s.calls == 5


def test_date_windows_monthly_and_yearly():
    months = list(extract.date_windows(date(2022, 8, 1), date(2022, 10, 15), 1))
    assert months == [(date(2022, 8, 1), date(2022, 8, 31)), (date(2022, 9, 1), date(2022, 9, 30)),
                      (date(2022, 10, 1), date(2022, 10, 15))]
    years = list(extract.date_windows(date(2015, 1, 1), date(2016, 6, 30), 12))
    assert years == [(date(2015, 1, 1), date(2015, 12, 31)), (date(2016, 1, 1), date(2016, 6, 30))]
    assert list(extract.date_windows(date(2026, 1, 10), date(2026, 1, 5), 1)) == []


def test_backfill_call_counts():
    aq = list(extract.date_windows(date(2022, 8, 1), date(2026, 11, 26), 1))
    wx = list(extract.date_windows(date(2015, 1, 1), date(2026, 11, 21), 12))
    assert (len(aq) * 5, len(wx) * 5) == (260, 60)


def test_save_raw_local(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "S3_BUCKET", None)
    key = extract.save_raw({"a": 1}, "weather", "Delhi", "2024-01-01", "2024-01-31", ingest_date="2024-02-01")
    assert key == "air_quality/raw/weather/city=delhi/ingest_date=2024-02-01/2024-01-01_2024-01-31.json"
    assert (tmp_path / "data" / key).exists()


# ---- transform -----------------------------------------------------------------------------
def test_aq_daily_aggregation():
    out = transform.aq_hourly_to_daily(aq_payload(days=3, bad_pm=5), "Delhi")
    assert list(out["obs_date"].dt.strftime("%Y-%m-%d")) == ["2024-03-01", "2024-03-02", "2024-03-03"]
    day1 = out.iloc[0]
    assert day1["aq_obs_count"] == 23                      # one NaN hour is not counted
    assert day1["pm2_5_max"] == 23.0
    assert day1["pm2_5_mean"] == pytest.approx((sum(range(24)) - 5) / 23)
    assert {"no2_mean", "o3_mean", "us_aqi_mean", "pm10_mean"} <= set(out.columns)
    assert (out["city"] == "Delhi").all()


def test_aq_last_day_filter():
    out = transform.aq_hourly_to_daily(aq_payload(days=3), "Delhi", last_day="2024-03-02")
    assert len(out) == 2


def test_weather_ok_and_unit_guard():
    out = transform.weather_to_daily(wx_payload(), "Delhi")
    assert list(out.columns) == ["city", "obs_date", "temp_max_c", "temp_min_c", "precip_mm", "wind_max_kmh"]
    assert out["precip_mm"].tolist() == [0.0, 4.2]
    with pytest.raises(ValueError):
        transform.weather_to_daily(wx_payload(units={"temperature_2m_max": "°F", "temperature_2m_min": "°C",
                                                     "precipitation_sum": "mm", "wind_speed_10m_max": "km/h"}), "Delhi")


def cpcb_raw():
    return pd.DataFrame({
        "Date": ["2015-05-01", "2015-05-01", "2015-05-02", "2015-05-02", "not a date", "2015-05-04", "2015-05-05", "2015-05-06"],
        "City": ["Delhi", "Delhi", "Delhi", "Mumbai", "Delhi", "Delhi", "Pune", "Delhi"],
        "No. Stations": [10, 10, 11, 5, 9, 9, 3, 9],
        "Air Quality": ["very poor", "Poor", "Moderate", "good", "Poor", "Poor", "Poor", "Poor"],
        "Index Value": [350, 360, 150, 40, 200, 600, 210, None],
        "Prominent Pollutant": ["pm2.5", "PM10", "OZONE", "o3", "PM10", "PM10", "PM10", "PM10"],
    })


def test_clean_cpcb_rules():
    clean, rejects = transform.clean_cpcb(cpcb_raw(), ["Delhi", "Mumbai"])
    assert len(clean) == 3                                   # Pune is dropped, not rejected
    assert set(rejects["reason"]) == {"duplicate city and date", "missing or invalid date",
                                      "AQI outside 0-500", "missing or invalid AQI"}
    assert clean.loc[clean["city"] == "Delhi", "cpcb_category"].tolist() == ["Very Poor", "Moderate"]
    assert "O3" in clean["prominent_pollutant"].tolist()
    assert list(clean.columns) == ["city", "obs_date", "cpcb_aqi", "cpcb_category", "prominent_pollutant", "cpcb_stations"]


def test_clean_cpcb_accepts_derived_table_headers_and_stops_on_missing():
    raw = cpcb_raw().rename(columns={"Date": "date", "City": "city", "Index Value": "aqi"})
    clean, _ = transform.clean_cpcb(raw, ["Delhi", "Mumbai"])
    assert len(clean) == 3
    with pytest.raises(ValueError):
        transform.clean_cpcb(cpcb_raw().drop(columns=["Index Value"]), ["Delhi"])


# ---- quality -------------------------------------------------------------------------------
def test_split_by_ranges():
    df = pd.DataFrame({"city": ["a", "a", "a"], "obs_date": pd.date_range("2024-01-01", periods=3),
                       "pm2_5_mean": [20.0, -3.0, 5000.0], "temp_max_c": [30.0, 31.0, np.nan]})
    clean, rejects = quality.split_by_ranges(df)
    assert len(clean) == 1 and len(rejects) == 2
    assert all("pm2_5_mean outside" in r for r in rejects["reason"])


def test_missing_days():
    df = pd.DataFrame({"city": ["a"] * 3, "obs_date": pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-05"])})
    gaps = quality.missing_days(df, "2024-01-01", "2024-01-05")
    assert gaps["obs_date"].dt.strftime("%Y-%m-%d").tolist() == ["2024-01-03", "2024-01-04"]


def test_flag_anomalies_finds_spike_and_ignores_normal_noise():
    rng = np.random.default_rng(7)
    days = pd.date_range("2024-01-01", periods=90)
    base = 80 + rng.normal(0, 4, 90)
    base[60] = 400                                            # injected spike
    fact = pd.DataFrame({"city": "Delhi", "obs_date": days, "pm2_5_mean": base})
    flags = quality.flag_anomalies(fact, ["pm2_5_mean"])
    assert pd.Timestamp("2024-03-01") in set(flags["obs_date"])          # day 61 = index 60
    assert len(flags) <= 3                                    # noise is not flagged wholesale
    assert (flags["rule_name"] == "robust_z").all()


def test_flag_anomalies_needs_history_and_handles_gaps():
    days = pd.date_range("2024-01-01", periods=10)
    fact = pd.DataFrame({"city": "Delhi", "obs_date": days, "pm2_5_mean": [1, 2, 3, 4, 5, 6, 7, 8, 9, 500.0]})
    assert quality.flag_anomalies(fact, ["pm2_5_mean"]).empty            # fewer than 14 past days
    gappy = pd.DataFrame({"city": "Delhi", "obs_date": pd.to_datetime(["2024-01-01", "2024-03-01"]), "pm2_5_mean": [1.0, 2.0]})
    assert quality.flag_anomalies(gappy, ["pm2_5_mean"]).empty


# ---- load (SQL text and row preparation; the database itself is not touched) -------------------
def test_merge_sql_shape():
    sql = load.merge_sql("stg_wx_daily")
    assert sql.startswith("MERGE INTO fact_city_day t USING (SELECT c.city_id, s.obs_date, s.temp_max_c")
    assert "FROM stg_wx_daily s JOIN dim_city c ON c.city_name = s.city" in sql
    assert "t.precip_mm = src.precip_mm" in sql and "t.updated_at = SYSTIMESTAMP" in sql
    assert "INSERT (city_id, obs_date, temp_max_c, temp_min_c, precip_mm, wind_max_kmh)" in sql
    for stage in load.SOURCES:
        load.merge_sql(stage)


def test_rows_turn_nan_into_none_and_use_python_types():
    df = pd.DataFrame({"city": ["Delhi"], "obs_date": [pd.Timestamp("2024-01-01")],
                       "temp_max_c": [np.nan], "temp_min_c": [np.float64(20.5)],
                       "precip_mm": [np.int64(3)], "wind_max_kmh": [12.0]})
    row = load._rows(df, ["city", "obs_date", "temp_max_c", "temp_min_c", "precip_mm", "wind_max_kmh"])[0]
    assert row[2] is None and type(row[3]) is float and type(row[4]) is int


# ---- orchestration with the database and the network replaced by stubs ------------------------
def test_run_end_to_end_with_stubs(monkeypatch, tmp_path):
    from aqwx import run as runner

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "S3_BUCKET", None)
    (tmp_path / "data" / "inbox").mkdir(parents=True)
    cpcb_raw().to_csv(config.CPCB_LOCAL_PATH, index=False)
    log = {"stage": {}, "merge": [], "wm": {}, "finish": None, "flags": None}

    class Conn:
        def rollback(self): pass
        def close(self): pass

    def fake_fetch_aq(city, start, end, session=None):
        n = (end - start).days + 1
        return aq_payload(start=str(start), days=n)

    def fake_fetch_wx(city, start, end, session=None):
        days = pd.date_range(start, end)
        return {"daily_units": wx_payload()["daily_units"], "daily": {
            "time": [d.strftime("%Y-%m-%d") for d in days],
            "temperature_2m_max": [33.0] * len(days), "temperature_2m_min": [22.0] * len(days),
            "precipitation_sum": [0.0] * len(days), "wind_speed_10m_max": [15.0] * len(days)}}

    monkeypatch.setattr(extract, "fetch_air_quality", fake_fetch_aq)
    monkeypatch.setattr(extract, "fetch_weather", fake_fetch_wx)
    monkeypatch.setattr(config, "HISTORY_START_AQ", "2026-10-01")
    monkeypatch.setattr(config, "HISTORY_START_WX", "2026-09-01")
    monkeypatch.setattr(load, "connect", lambda: Conn())
    monkeypatch.setattr(load, "start_run", lambda c, p: 42)
    monkeypatch.setattr(load, "seed_cities", lambda c, cities, tz: None)
    monkeypatch.setattr(load, "log_rejects", lambda c, rid, src, rej: len(rej))
    monkeypatch.setattr(load, "load_stage", lambda c, st, df: log["stage"].setdefault(st, len(df)))
    monkeypatch.setattr(load, "count_unknown_cities", lambda c, st: 0)
    monkeypatch.setattr(load, "merge_fact", lambda c, st: log["merge"].append(st))
    monkeypatch.setattr(load, "set_watermark", lambda c, s, d: log["wm"].__setitem__(s, d))
    monkeypatch.setattr(load, "get_watermark", lambda c, s, default: log["wm"].get(s, default))
    monkeypatch.setattr(load, "read_fact", lambda c, since: pd.DataFrame(
        {"city": "Delhi", "obs_date": pd.date_range("2026-09-01", periods=40),
         "cpcb_aqi": np.nan, "pm2_5_mean": 50.0, "pm10_mean": 90.0, "temp_max_c": 33.0}))
    monkeypatch.setattr(load, "replace_anomalies", lambda c, f, since: log.__setitem__("flags", len(f)))
    monkeypatch.setattr(load, "finish_run", lambda c, rid, st, r, l, x, msg=None: log.__setitem__("finish", (st, r, l, x, msg)))

    runner.run("backfill")
    assert log["finish"][0] == "OK"
    assert log["merge"] == ["stg_cpcb_daily", "stg_aq_daily", "stg_wx_daily"]
    assert log["stage"]["stg_cpcb_daily"] == 3
    assert set(log["wm"]) == {"air_quality", "weather"}
    assert log["wm"]["weather"] == date.today() - pd.Timedelta(days=config.WX_LAG_DAYS)
    assert log["finish"][3] == 4                                   # four CPCB rejects
    assert any((tmp_path / "data").rglob("*.json"))

    log["merge"].clear()
    runner.run("daily")
    assert log["merge"] == ["stg_aq_daily", "stg_wx_daily"]       # no CPCB step in the daily run
    assert log["finish"][0] == "OK"
