import os

LINE_CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")
LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")

# Public HTTPS base URL of this service (e.g. https://stockv-xxxx.a.run.app).
# If unset, it is derived from the incoming request.
BASE_URL = os.environ.get("BASE_URL", "").rstrip("/")

CHART_DIR = os.environ.get("CHART_DIR", "/tmp/stockv-charts")
CHART_TTL_SECONDS = 30 * 60

# Optional Google Cloud Storage bucket for persistent chart PNG hosting.
# When set (e.g. "stockv-linebot-charts"), rendered charts are uploaded to GCS
# and served directly via https://storage.googleapis.com/<bucket>/<object>.
# When unset, charts fall back to local CHART_DIR served by /charts/{name}.
GCS_CHART_BUCKET = os.environ.get("GCS_CHART_BUCKET", "").strip()
GCS_CHART_PREFIX = os.environ.get("GCS_CHART_PREFIX", "charts").strip("/")
GCS_CHART_CACHE_CONTROL = os.environ.get(
    "GCS_CHART_CACHE_CONTROL", "public, max-age=604800"
).strip()

USER_COOLDOWN_SECONDS = float(os.environ.get("USER_COOLDOWN_SECONDS", "4"))
GROUP_CMD_COOLDOWN_SECONDS = float(os.environ.get("GROUP_CMD_COOLDOWN_SECONDS", "30"))
DAILY_REQUEST_LIMIT = int(os.environ.get("DAILY_REQUEST_LIMIT", "1500"))

TDCC_SNAPSHOT_URL = os.environ.get(
    "TDCC_SNAPSHOT_URL",
    "https://storage.googleapis.com/stockv-linebot-data/tdcc_latest.json",
)

# Optional FinMind API token (free tier works without token at 300 req/hr;
# registered free token raises quota to 600 req/hr).
FINMIND_API_TOKEN = os.environ.get("FINMIND_API_TOKEN", "").strip()
