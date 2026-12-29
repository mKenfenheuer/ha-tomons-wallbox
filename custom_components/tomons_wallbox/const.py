"""Constants for the Tomons Wallbox integration."""

DOMAIN = "tomons_wallbox"
MANUFACTURER = "Tomons"

API_BASE = "https://tomons-app.licheng-tech.com/api/"
DEFAULT_BROKER = "mqtt.licheng-tech.com"
DEFAULT_PORT = 1883

# App constant that protects the encrypted fields of API responses.
RESPONSE_SECRET = '8f3a9b2c7d4e1f6a5b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f0a1b'

CONF_AUTH_ID = "auth_id"
CONF_MAC = "mac"
CONF_NAME = "name"
CONF_KEYS = "keys"
CONF_MQTT_USER = "mqtt_user"
CONF_MQTT_PASSWORD = "mqtt_password"
CONF_BROKER = "broker"
CONF_PORT = "port"
CONF_TLS = "tls"

POLL_SECONDS = 30
SLOW_POLL_SECONDS = 300
# Seconds without a valid frame before entities become unavailable.
STALE_SECONDS = 120
# Consecutive undecodable frames before the stored keys count as outdated.
MAX_UNDECODABLE = 10
# Hard limits for the current limit, independent of what the wallbox reports.
MIN_CURRENT_A = 6
MAX_CURRENT_A = 32
# Limits for the charge settings.
MAX_ENERGY_LIMIT_KWH = 200
MAX_DELAY_MINUTES = 1440
