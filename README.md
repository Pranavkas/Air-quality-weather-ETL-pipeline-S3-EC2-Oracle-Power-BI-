# Air Quality & Weather ETL Pipeline (S3 · EC2 · Oracle · Power BI)

An end-to-end data engineering pipeline that extracts daily air quality and weather data for 5 Indian cities (**Delhi, Mumbai, Bengaluru, Chennai, Lucknow**), archives raw API responses in **AWS S3**, transforms and validates metrics at the **city-day grain**, loads them idempotently into **Oracle 21c XE** (`MERGE` upserts + watermarks + anomaly detection), and exports marts for **Power BI** reporting.

---

## Architecture

```text
  [CPCB CSV (Zenodo 2015–2023)] ──────────────────────────┐
                                                           ▼
  [Open-Meteo Air Quality API] ──► [AWS S3 Raw JSON] ──► [Transform & Quality] ──► [Oracle Staging] ──► [fact_city_day] ──► [Power BI]
                                                           ▲                                                   │
  [Open-Meteo Weather API]     ──► [AWS S3 Raw JSON] ──────┘                                            [anomaly_flag]
```

### Data Sources
- **CPCB AQI Bulletins (Zenodo CSV):** Historical Indian station AQI, category, prominent pollutant, and station count (`2015–2023`).
- **Open-Meteo Air Quality API (CAMS):** Hourly `pm2_5`, `pm10`, `nitrogen_dioxide`, `ozone`, and `us_aqi` (`2022-08-01` → present), aggregated to daily mean/max.
- **Open-Meteo Historical Weather API (ERA5):** Daily `temperature_2m_max`, `temperature_2m_min`, `precipitation_sum`, and `wind_speed_10m_max` (`2015-01-01` → `today - 5 days`).

---

## Project Structure

```text
Air_Quality/
├── aqwx/
│   ├── config.py              # Cities, API URLs, history dates, auto .env loader
│   ├── extract.py             # API client with exponential-backoff retries + S3/local raw storage
│   ├── transform.py           # City-day aggregation, unit checks, CPCB CSV cleaning
│   ├── quality.py             # Range validation + 30-day rolling median/MAD robust z-score anomalies
│   ├── load.py                # Oracle staging, MERGE upserts, watermarks, run_log, reject_row
│   └── run.py                 # CLI entry point (backfill | daily)
├── sql/
│   └── ddl.sql                # Oracle 21c XE schema (dim_city, stg_*, fact_city_day, anomaly_flag, etc.)
├── scripts/
│   ├── export_for_powerbi.py  # Exports Oracle marts + CPCB/PM2.5 correlation to powerbi/data/*.csv
│   └── run_daily.sh           # Linux cron wrapper for daily runs
├── tests/
│   └── test_aqwx.py           # Unit tests for extract, transform, quality, and SQL builders
├── .env.example               # Environment variable template
└── requirements.txt           # Python dependencies
```

---

## Setup & Usage

### 1. Install Dependencies
```bash
pip install -r requirements.txt
```

### 2. Configure Environment
Copy `.env.example` to `.env` and fill in your Oracle 21c XE and AWS S3 credentials (`aqwx/config.py` loads `.env` automatically):
```env
ORA_USER=your_oracle_user
ORA_PASSWORD=your_oracle_password
ORA_DSN=<ec2-public-ip>:1521/XEPDB1
S3_BUCKET=your-s3-bucket-name
CPCB_CSV=data/inbox/India_AQI_Bulletins_Master.csv
AWS_DEFAULT_REGION=ap-south-1
AWS_ACCESS_KEY_ID=your_aws_access_key_id
AWS_SECRET_ACCESS_KEY=your_aws_secret_access_key
```

### 3. Create Oracle Schema
Run `sql/ddl.sql` once against your Oracle `XEPDB1` database to create `dim_city`, `stg_cpcb_daily`, `stg_aq_daily`, `stg_wx_daily`, `fact_city_day`, `anomaly_flag`, `reject_row`, `ctl_watermark`, and `run_log`.

### 4. Run Backfill (One-Time Historical Load)
Place `India_AQI_Bulletins_Master.csv` (from Zenodo DOI `10.5281/zenodo.11146316`) at `data/inbox/India_AQI_Bulletins_Master.csv`, then run:
```bash
python -m aqwx.run backfill
```

### 5. Run Daily Incremental Updates
Fetches from `ctl_watermark - 7 days` (`OVERLAP_DAYS`) to capture recent revisions and new days:
```bash
python -m aqwx.run daily
```

### 6. Export for Power BI
Exports `dim_city.csv`, `fact_city_day.csv` (with `month_start` and `wet_day`), `anomaly_flag.csv`, and `source_check.csv` into `powerbi/data/`:
```bash
python scripts/export_for_powerbi.py
```

### 7. Run Unit Tests
```bash
python -m pytest
```

---

## Sample Output & Results

- **`fact_city_day`:** `21,800` city-day rows across 5 cities (`2015–present`) — see [samples/fact_city_day_sample.csv](samples/fact_city_day_sample.csv) (50 rows from 2023 with all 3 sources populated).
- **`anomaly_flag`:** `1,885` flagged `robust_z` anomalies — see [samples/anomaly_flag_sample.csv](samples/anomaly_flag_sample.csv).
- **CPCB AQI vs. Open-Meteo `pm2_5_mean` correlation** ([samples/source_check.csv](samples/source_check.csv)):

| City | Overlap Days | Pearson Correlation (`cpcb_pm25_corr`) |
|---|---:|---:|
| Bengaluru | 515 | 0.6957 |
| Chennai | 513 | 0.6702 |
| Delhi | 515 | 0.7337 |
| Lucknow | 515 | 0.7619 |
| Mumbai | 514 | 0.8431 |

---

## Attribution
- Air Quality & Weather data: [Open-Meteo](https://open-meteo.com/) (CAMS & ERA5)
- Historical Indian AQI bulletins: CPCB via Zenodo (`10.5281/zenodo.11146316`)
