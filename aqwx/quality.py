"""Quality checks and anomaly flags."""
import numpy as np
import pandas as pd

# Plausible bounds; a value outside is rejected, not loaded.
RANGES = {
    "pm2_5_mean": (0, 1000), "pm10_mean": (0, 2000),
    "temp_max_c": (-10, 55), "temp_min_c": (-10, 55),
    "precip_mm": (0, 500), "wind_max_kmh": (0, 250),
}


def split_by_ranges(df, ranges=RANGES):
    """Return (clean, rejects). A row is rejected if any present value is outside its range."""
    reason = pd.Series("", index=df.index)
    for col, (lo, hi) in ranges.items():
        if col in df.columns:
            bad = df[col].notna() & ~df[col].between(lo, hi)
            reason = reason.mask(bad & (reason == ""), f"{col} outside {lo} to {hi}")
    rejects = df[reason != ""].assign(reason=reason[reason != ""])
    return df[reason == ""].copy(), rejects


def missing_days(df, start, end):
    """List the (city, date) pairs with no row between start and end."""
    full = pd.date_range(start, end, freq="D")
    out = []
    for city, g in df.groupby("city"):
        gap = full.difference(pd.DatetimeIndex(g["obs_date"]))
        out += [{"city": city, "obs_date": d} for d in gap]
    return pd.DataFrame(out, columns=["city", "obs_date"])


def _mad(window):
    window = window[~np.isnan(window)]
    return np.median(np.abs(window - np.median(window)))


def flag_anomalies(fact, metrics, window=30, min_periods=14, threshold=3.5):
    """Robust z-score against the trailing window (median and MAD), excluding the day itself."""
    cols = ["city", "obs_date", "metric", "metric_value", "baseline", "score", "rule_name"]
    rows = []
    for city, g in fact.sort_values("obs_date").groupby("city"):
        g = g.set_index("obs_date").asfreq("D")
        for metric in metrics:
            s = g[metric].astype(float)
            past = s.shift(1)
            med = past.rolling(window, min_periods=min_periods).median()
            mad = past.rolling(window, min_periods=min_periods).apply(_mad, raw=True)
            z = 0.6745 * (s - med) / mad.where(mad > 0)
            for day in z.index[z.abs() > threshold]:
                rows.append({
                    "city": city, "obs_date": day, "metric": metric,
                    "metric_value": float(s[day]), "baseline": float(med[day]),
                    "score": float(z[day]), "rule_name": "robust_z",
                })
    return pd.DataFrame(rows, columns=cols)
