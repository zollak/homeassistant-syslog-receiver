DOMAIN = "syslog_receiver"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 514
DEFAULT_PROTOCOL = "UDP"
DEFAULT_USE_TLS = False
DEFAULT_ALLOWED_IPS = ""
DEFAULT_MIN_SEVERITY = "info"
DEFAULT_INSTANCE_NAME = "Syslog Receiver"
DEFAULT_CERTFILE = ""
DEFAULT_KEYFILE = ""
# Receive through the aio-syslog-netflow library instead of server.py (off by default)
CONF_USE_AIO_SYSLOG_NETFLOW = "use_aio_syslog_netflow"
DEFAULT_USE_AIO_SYSLOG_NETFLOW = False
# Needs the aio-syslog-netflow option: receive NetFlow (v5, v9, IPFIX) instead of syslog
PROTOCOL_NETFLOW = "NetFlow"
PROTOCOLS = ("UDP", "TCP", PROTOCOL_NETFLOW)
NETFLOW_WINDOW_SECONDS = 60  # the flows sensor counts per minute
# Needs the aio-syslog-netflow option: the device whose lines are read into fields
# and detected events (the library's parser names)
CONF_DEVICE = "device"
DEVICE_NONE = "none"
DEVICES = (
    DEVICE_NONE,
    "sophos_sfos",
    "pf_firewall",
    "unifi",
    "openwrt",
    "mikrotik",
    "linux_firewall",
)
EVENT_DETECTED = "syslog_receiver_detected"
MIN_SEVERITY_LEVELS = {
    "emerg": 0,
    "alert": 1,
    "crit": 2,
    "err": 3,
    "warning": 4,
    "notice": 5,
    "info": 6,
    "debug": 7
}
DEFAULT_ENCODING = "utf-8"
COMMON_ENCODINGS = [
    "utf-8",
    "latin1",
    "windows-1252",
    "ascii",
    "utf-16",
    "gbk",
    "big5",
    "Other…"
]