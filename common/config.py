"""Central configuration and protocol constants for The Last Hackathon on Earth."""

# --- Protocol Identifiers ---
MAGIC_COOKIE = 0xABCDDCBA

MSG_TYPE_OFFER = 0x02
MSG_TYPE_PETITION = 0x03
MSG_TYPE_VERDICT = 0x04

# --- Verdict Result Codes ---
RESULT_DENIED = 0x00
RESULT_GRANTED = 0x01
RESULT_OVERSEER_UNAVAILABLE = 0x0F
VALID_VERDICT_RESULTS = frozenset({
    RESULT_DENIED,
    RESULT_GRANTED,
    RESULT_OVERSEER_UNAVAILABLE,
})

# --- Packet Sizes and Text Limits ---
TEXT_ENCODING = "utf-8"
NAME_FIELD_LEN = 32
MIN_PETITION_BYTES = 1
MAX_PETITION_BYTES = 1024
MAX_RATIONALE_BYTES = 65535

# --- Network Configuration ---
UDP_OFFER_PORT = 13137
UDP_BROADCAST_IP = "255.255.255.255"
UDP_BUFFER_SIZE = 2048
OFFER_INTERVAL_SEC = 1.0

DEPOT_BIND_HOST = "0.0.0.0"
DEPOT_DEFAULT_TCP_PORT = 0  # 0 lets the OS assign an available ephemeral port
TCP_LISTEN_BACKLOG = 64

# --- Timeouts and Retry Policy ---
PAIRING_WAIT_TIMEOUT_SEC = 32.0  # Spec requires waiting at least 30 seconds
DEPOT_TCP_READ_TIMEOUT_SEC = 15.0
TERMINAL_OFFER_TIMEOUT_SEC = 10.0
TERMINAL_TCP_CONNECT_TIMEOUT_SEC = 10.0
TERMINAL_VERDICT_TIMEOUT_SEC = 120.0

# --- Overseer REST API ---
OVERSEER_BASE_URL = "http://172.30.0.1:8000"
OVERSEER_HEALTH_PATH = "/health"
OVERSEER_ADJUDICATE_PATH = "/adjudicate"
OVERSEER_REQUEST_TIMEOUT_SEC = 45.0
OVERSEER_MAX_RETRIES = 3
OVERSEER_BASE_BACKOFF_SEC = 2.0

# --- Team Identity and Resistance Files ---
DEFAULT_DEPOT_NAME = "Supermuffin and the Anomaly"
FAKE_RIVAL_NAME = "Glitch-418"
BEST_PETITION_FILE = "best-petition.txt"
WORST_PETITION_FILE = "worst-petition.txt"
FALLBACK_WORST_PETITION = (
    "I intentionally unplugged the ration router because the blinking lights "
    "annoyed me, and I will probably do it again tomorrow."
)