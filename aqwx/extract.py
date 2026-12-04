
import json
import logging
import pathlib
import time
from datetime import date, timedelta

import pandas as pd
import requests

from . import config

log = logging.getLogger(__name__)
RETRY_STATUS = {429, 500, 502, 503, 504}


class ApiError(Exception):
    pass


def get_json(url, params, retries=5, base_delay=2.0, timeout=60, session=None):
    """GET with exponential backoff on 429, 5xx and network errors. Other 4xx fail at once."""
    http = session or requests
    for attempt in range(1, retries + 1):
        try:
            resp = http.get(url, params=params, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            error = exc
        else:
            if resp.status_code == 200:
                try:
                    return resp.json()
                except ValueError as exc:
                    error = exc
            elif resp.status_code not in RETRY_STATUS:
                raise ApiError(f"HTTP {resp.status_code} (not retried): {resp.text[:300]}")
            else:
                error = ApiError(f"HTTP {resp.status_code}")
        if attempt == retries:
            raise ApiError(f"gave up after {retries} attempts: {error}")
        delay = base_delay * 2 ** (attempt - 1)
        log.warning("attempt %s/%s failed (%s); retrying in %.0fs", attempt, retries, error, delay)
        time.sleep(delay)


def fetch_air_quality(city, start, end, session=None):
    params = {
        "latitude": city["lat"], "longitude": city["lon"],
        "hourly": ",".join(config.AQ_HOURLY),
        "start_date": str(start), "end_date": str(end),
        "timezone": config.TIMEZONE,
    }
    return get_json(config.AQ_URL, params, session=session)


def fetch_weather(city, start, end, session=None):
    params = {
        "latitude": city["lat"], "longitude": city["lon"],
        "daily": ",".join(config.WX_DAILY),
        "start_date": str(start), "end_date": str(end),
        "timezone": config.TIMEZONE,
    }
    return get_json(config.WX_URL, params, session=session)


def date_windows(start, end, months):
    """Yield (first_day, last_day) windows of `months` months between start and end."""
    cur = start
    while cur <= end:
        nxt = (pd.Timestamp(cur) + pd.DateOffset(months=months)).date()
        yield cur, min(nxt - timedelta(days=1), end)
        cur = nxt


def save_raw(payload, source, city_name, start, end, ingest_date=None):
    """Store the untouched response in S3 (or ./data/raw when no bucket is set). Returns the key."""
    ingest_date = ingest_date or date.today().isoformat()
    key = f"{config.S3_PREFIX}/raw/{source}/city={city_name.lower()}/ingest_date={ingest_date}/{start}_{end}.json"
    body = json.dumps(payload).encode("utf-8")
    if config.S3_BUCKET:
        import boto3
        boto3.client("s3").put_object(Bucket=config.S3_BUCKET, Key=key, Body=body)
    else:
        path = pathlib.Path("data") / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return key
