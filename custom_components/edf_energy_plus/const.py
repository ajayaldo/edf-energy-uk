"""Constants for EDF Energy UK (Kraken)."""
from datetime import timedelta

DOMAIN = "edf_energy_plus"
SOURCE_DOMAIN = "edf_energy"  # the existing integration, whose login can be reused
API_URL = "https://api.edfgb-kraken.energy/v1/graphql/"

CONF_ACCOUNT = "account_id"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_REFRESH_EXPIRES = "refresh_expires"

HOURLY = timedelta(hours=1)
SLOW = timedelta(hours=6)
LIVE = timedelta(minutes=1)
