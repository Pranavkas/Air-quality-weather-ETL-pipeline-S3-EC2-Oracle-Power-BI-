
import os

import pandas as pd

SOURCES = {
    "stg_cpcb_daily": ["cpcb_aqi", "cpcb_category", "prominent_pollutant", "cpcb_stations"],
    "stg_aq_daily": ["pm2_5_mean", "pm2_5_max", "pm10_mean", "no2_mean", "o3_mean", "us_aqi_mean", "aq_obs_count"],
    "stg_wx_daily": ["temp_max_c", "temp_min_c", "precip_mm", "wind_max_kmh"],
}


def connect():
    import oracledb  # thin mode: no Oracle Client install needed
    return oracledb.connect(
        user=os.environ["ORA_USER"], password=os.environ["ORA_PASSWORD"], dsn=os.environ["ORA_DSN"]
    )


def _clean(df, cols):
    sub = df[cols]
    return sub.astype(object).where(sub.notna(), None)


def _rows(df, cols):
    return [tuple(r) for r in _clean(df, cols).itertuples(index=False, name=None)]


def _records(df, cols):
    return _clean(df, cols).to_dict("records")


def merge_sql(stage):
    """Build the MERGE that upserts one source's columns into fact_city_day."""
    cols = SOURCES[stage]
    set_clause = ", ".join(f"t.{c} = src.{c}" for c in cols)
    insert_cols = ", ".join(["city_id", "obs_date", *cols])
    insert_vals = ", ".join(f"src.{c}" for c in ["city_id", "obs_date", *cols])
    select_cols = ", ".join(f"s.{c}" for c in cols)
    return (
        "MERGE INTO fact_city_day t "
        f"USING (SELECT c.city_id, s.obs_date, {select_cols} "
        f"FROM {stage} s JOIN dim_city c ON c.city_name = s.city) src "
        "ON (t.city_id = src.city_id AND t.obs_date = src.obs_date) "
        f"WHEN MATCHED THEN UPDATE SET {set_clause}, t.updated_at = SYSTIMESTAMP "
        f"WHEN NOT MATCHED THEN INSERT ({insert_cols}) VALUES ({insert_vals})"
    )


def load_stage(conn, stage, df):
    """Empty the staging table, then insert this run's rows."""
    cols = ["city", "obs_date", *SOURCES[stage]]
    with conn.cursor() as cur:
        cur.execute(f"TRUNCATE TABLE {stage}")
        if len(df):
            binds = ", ".join(f":{i + 1}" for i in range(len(cols)))
            cur.executemany(f"INSERT INTO {stage} ({', '.join(cols)}) VALUES ({binds})", _rows(df, cols))
    conn.commit()
    return len(df)


def count_unknown_cities(conn, stage):
    sql = f"SELECT COUNT(*) FROM {stage} s WHERE NOT EXISTS (SELECT 1 FROM dim_city c WHERE c.city_name = s.city)"
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchone()[0]


def merge_fact(conn, stage):
    with conn.cursor() as cur:
        cur.execute(merge_sql(stage))
        merged = cur.rowcount
    conn.commit()
    return merged


def seed_cities(conn, cities, tz):
    sql = (
        "MERGE INTO dim_city t USING (SELECT :name AS city_name, :lat AS latitude, :lon AS longitude, "
        ":tz AS tz_name FROM dual) src ON (t.city_name = src.city_name) "
        "WHEN MATCHED THEN UPDATE SET t.latitude = src.latitude, t.longitude = src.longitude, t.tz_name = src.tz_name "
        "WHEN NOT MATCHED THEN INSERT (city_name, latitude, longitude, tz_name) "
        "VALUES (src.city_name, src.latitude, src.longitude, src.tz_name)"
    )
    with conn.cursor() as cur:
        cur.executemany(sql, [{**c, "tz": tz} for c in cities])
    conn.commit()


def get_watermark(conn, source, default):
    with conn.cursor() as cur:
        cur.execute("SELECT last_date FROM ctl_watermark WHERE source_name = :s", s=source)
        row = cur.fetchone()
    return row[0].date() if row else default


def set_watermark(conn, source, last_date):
    sql = (
        "MERGE INTO ctl_watermark t USING (SELECT :s AS source_name, :d AS last_date FROM dual) src "
        "ON (t.source_name = src.source_name) "
        "WHEN MATCHED THEN UPDATE SET t.last_date = src.last_date, t.updated_at = SYSTIMESTAMP "
        "WHEN NOT MATCHED THEN INSERT (source_name, last_date) VALUES (src.source_name, src.last_date)"
    )
    with conn.cursor() as cur:
        cur.execute(sql, s=source, d=last_date)
    conn.commit()


def start_run(conn, pipeline):
    with conn.cursor() as cur:
        run_id = cur.var(int)
        cur.execute(
            "INSERT INTO run_log (pipeline, started_at, status) VALUES (:p, SYSTIMESTAMP, 'RUNNING') "
            "RETURNING run_id INTO :rid", p=pipeline, rid=run_id,
        )
    conn.commit()
    return run_id.getvalue()[0]


def finish_run(conn, run_id, status, rows_read, rows_loaded, rows_rejected, message=None):
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE run_log SET finished_at = SYSTIMESTAMP, status = :st, rows_read = :r, rows_loaded = :l, "
            "rows_rejected = :x, message = :m WHERE run_id = :id",
            st=status, r=rows_read, l=rows_loaded, x=rows_rejected, m=(message or "")[:500], id=run_id,
        )
    conn.commit()


def log_rejects(conn, run_id, source, rejects):
    if rejects.empty:
        return 0
    data = [
        {"run_id": run_id, "source": source, "ref": f"{r.city}|{pd.Timestamp(r.obs_date).date()}", "reason": r.reason}
        for r in rejects.itertuples(index=False)
    ]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO reject_row (run_id, source_name, row_ref, reason) VALUES (:run_id, :source, :ref, :reason)",
            data,
        )
    conn.commit()
    return len(data)


def read_fact(conn, since):
    sql = (
        "SELECT c.city_name AS city, f.obs_date, f.cpcb_aqi, f.pm2_5_mean, f.pm10_mean, f.temp_max_c "
        "FROM fact_city_day f JOIN dim_city c ON c.city_id = f.city_id "
        "WHERE f.obs_date >= :since ORDER BY c.city_name, f.obs_date"
    )
    with conn.cursor() as cur:
        cur.execute(sql, since=since)
        cols = [d[0].lower() for d in cur.description]
        df = pd.DataFrame(cur.fetchall(), columns=cols)
    df["obs_date"] = pd.to_datetime(df["obs_date"])
    return df


def replace_anomalies(conn, flags, since):
    """Re-evaluate the window: delete its old flags, insert the new ones, in one transaction."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM anomaly_flag WHERE obs_date >= :since AND rule_name = 'robust_z'", since=since)
        if len(flags):
            cols = ["city", "obs_date", "metric", "metric_value", "baseline", "score", "rule_name"]
            cur.executemany(
                "INSERT INTO anomaly_flag (city_id, obs_date, metric, metric_value, baseline, score, rule_name) "
                "SELECT c.city_id, :obs_date, :metric, :metric_value, :baseline, :score, :rule_name "
                "FROM dim_city c WHERE c.city_name = :city",
                _records(flags, cols),
            )
    conn.commit()
    return len(flags)
