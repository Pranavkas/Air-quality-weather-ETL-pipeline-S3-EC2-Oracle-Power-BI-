"""Settings for the air quality and weather pipeline. Secrets come from environment variables."""
import os
import pathlib


def _load_dotenv(path=pathlib.Path(".env")):
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

CITIES = [
    {"name": "Delhi", "lat": 28.6139, "lon": 77.2090},
    {"name": "Mumbai", "lat": 19.0760, "lon": 72.8777},
    {"name": "Bengaluru", "lat": 12.9716, "lon": 77.5946},
    {"name": "Chennai", "lat": 13.0827, "lon": 80.2707},
    {"name": "Lucknow", "lat": 26.8467, "lon": 80.9462},
]
TIMEZONE = "Asia/Kolkata"

AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
WX_URL = "https://archive-api.open-meteo.com/v1/archive"
AQ_HOURLY = ["pm2_5", "pm10", "nitrogen_dioxide", "ozone", "us_aqi"]
WX_DAILY = ["temperature_2m_max", "temperature_2m_min", "precipitation_sum", "wind_speed_10m_max"]

HISTORY_START_WX = "2015-01-01"
HISTORY_START_AQ = "2022-08-01"   
WX_LAG_DAYS = 5                   
OVERLAP_DAYS = 7                  

# Download the Zenodo CSV 
CPCB_LOCAL_PATH = os.environ.get("CPCB_CSV", "data/inbox/India_AQI_Bulletins_Master.csv")

S3_BUCKET = os.environ.get("S3_BUCKET")            
S3_PREFIX = os.environ.get("S3_PREFIX", "air_quality")
