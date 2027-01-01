"""Constants for EDF Energy UK (Kraken)."""
from datetime import timedelta

DOMAIN = "edf_energy_uk"
API_URL = "https://api.edfgb-kraken.energy/v1/graphql/"

CONF_ACCOUNT = "account_id"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_REFRESH_EXPIRES = "refresh_expires"

# Optional second source for usage. The application ID is the public one in Bright's API document.
BRIGHT = "bright"
BRIGHT_URL = "https://api.glowmarkt.com/api/v0-1/"
BRIGHT_APP = "b0f1b774-a586-4f72-9edd-27ead8aa7a8d"
CONF_BRIGHT_EMAIL = "bright_email"
CONF_BRIGHT_PASSWORD = "bright_password"

HALF_HOUR = timedelta(minutes=30)
HOURLY = timedelta(hours=1)
SLOW = timedelta(hours=6)
LIVE = timedelta(minutes=1)
