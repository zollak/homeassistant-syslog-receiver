"""Optional receiver built on the aio-syslog-netflow library.

Used only when an entry has the option "use_aio_syslog_netflow" switched on. It
offers the same interface as SyslogServer in server.py (start, stop, sensors,
last_message, last_source, last_severity) and fires the same event, so the
sensor and every automation keep working. Without the option, server.py is used
exactly as before and this module is never imported.

What the library adds: one port shared with other integrations that use the
library (each receives only the senders it allows), RFC 6587 octet counting and
NUL framing on TCP, a bound on message size, RFC 5424 and RFC 3164 parsing,
certificate reload without a restart, and loss and health counters.
"""

from __future__ import annotations

import logging

import aio_syslog_netflow as asnf
from homeassistant.const import EVENT_HOMEASSISTANT_STOP

from .const import DOMAIN, MIN_SEVERITY_LEVELS

_LOGGER = logging.getLogger(__name__)

# Codecs Python reads ASCII-compatible: the library needs that for the syslog
# header. "utf-8" itself means "no extra codec", since UTF-8 is always tried first.
_UTF8_NAMES = {"utf-8", "utf8", "utf_8"}


def _get(config, options, key, default=None):
    """Option override, or the value from the config entry."""
    return options.get(key, config.get(key, default))


def build_spec(config, options) -> asnf.ListenerSpec:
    """The port this entry listens on, as the library describes it."""
    host = (_get(config, options, "host", "") or "").strip()
    port = int(_get(config, options, "port"))
    protocol = (_get(config, options, "protocol", "") or "").lower()
    use_tls = protocol in ("tcp", "tcp+tls") and bool(_get(config, options, "use_tls"))

    if protocol == "udp":
        transport = asnf.Transport.UDP
    elif use_tls:
        transport = asnf.Transport.TLS
    elif protocol in ("tcp", "tcp+tls"):
        transport = asnf.Transport.TCP
    else:
        raise asnf.ConfigError("protocol", f"unsupported protocol {protocol!r}")

    tls = None
    if use_tls:
        tls = asnf.TlsSettings(
            _get(config, options, "certfile"),
            _get(config, options, "keyfile") or None,
        )
    # An empty host means every address, IPv4 and IPv6, as in server.py.
    return asnf.ListenerSpec(transport, port, bind=host or None, tls=tls)


def build_subscription(config, options, owner: str, on_batch) -> asnf.Subscription:
    """What this entry wants from the port: its senders, severity and codec."""
    raw_ips = _get(config, options, "allowed_ips", "") or ""
    sources = [ip.strip() for ip in raw_ips.split(",") if ip.strip()]
    min_severity = MIN_SEVERITY_LEVELS.get(_get(config, options, "min_severity", "info"), 6)
    encoding = (_get(config, options, "encoding", "") or "").strip()
    legacy = None if not encoding or encoding.lower() in _UTF8_NAMES else encoding
    return asnf.Subscription(
        owner,
        sources,
        on_batch,
        max_severity=min_severity,
        include_no_pri=True,  # as server.py: a line without PRI passes with severity None
        keep_raw=True,
        legacy_encoding=legacy,
    )


def validate(config, options) -> dict[str, str]:
    """Check the settings without binding; map errors to the form's fields."""
    errors: dict[str, str] = {}
    raw_ips = _get(config, options, "allowed_ips", "") or ""
    if not [ip for ip in raw_ips.split(",") if ip.strip()]:
        errors["allowed_ips"] = "library_allowed_ips_required"
        return errors
    try:
        build_spec(config, options).validate()
        build_subscription(config, options, f"{DOMAIN}.validate", lambda batch: None).validate()
    except asnf.ConfigError as err:
        field = {
            "sources": "allowed_ips",
            "bind": "host",
            "port": "port",
            "transport": "protocol",
            "legacy_encoding": "encoding",
            "certfile": "certfile",
            "keyfile": "keyfile",
        }.get(err.field, "base")
        errors[field] = "library_invalid_value"
        _LOGGER.debug("aio-syslog-netflow refused %s: %s", err.field, err)
    except (TypeError, ValueError) as err:
        errors["base"] = "library_invalid_value"
        _LOGGER.debug("aio-syslog-netflow refused the settings: %s", err)
    return errors


class LibrarySyslogServer:
    """Receives syslog through aio-syslog-netflow and fires the same events as SyslogServer."""

    def __init__(self, hass, config, options, entry_id: str):
        self.hass = hass
        self.config = config
        self.options = options
        self.entry_id = entry_id

        self._handle = None
        self._remove_stop_listener = None

        # For sensor entity support, as in SyslogServer
        self.sensors = []
        self.last_message = None
        self.last_source = None
        self.last_severity = None

    async def start(self):
        """Subscribe this entry to the library's listener for its port."""
        spec = build_spec(self.config, self.options)
        subscription = build_subscription(
            self.config, self.options, f"{DOMAIN}.{self.entry_id}", self._on_batch
        )
        try:
            self._handle = await asnf.get_hub().subscribe(spec, subscription)
        except asnf.PortInUseError:
            _LOGGER.error(
                "Port %s/%s is in use by another program or integration that does not use "
                "aio-syslog-netflow (entries of this integration on the same port must all have "
                "the aio-syslog-netflow option on, or all off)",
                spec.transport.value.upper(), spec.port,
            )
            raise
        except asnf.ListenerConflictError as err:
            _LOGGER.error(
                "Port %s/%s is used with other settings by: %s",
                spec.transport.value.upper(), spec.port, ", ".join(err.owners),
            )
            raise

        async def _on_stop(_event):
            # The listener is gone once it fired: do not remove it again.
            self._remove_stop_listener = None
            await self.stop()

        # Home Assistant does not unload entries when it stops: close here, so the
        # last batch is delivered and TCP/TLS senders see an orderly close.
        self._remove_stop_listener = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, _on_stop
        )

    async def stop(self):
        """Close the subscription; the library frees the port when nobody uses it."""
        remove, self._remove_stop_listener = self._remove_stop_listener, None
        if remove is not None:
            remove()
        handle, self._handle = self._handle, None
        if handle is not None:
            await handle.close()

    def _on_batch(self, batch: asnf.Batch) -> None:
        """Called by the library in the event loop, at most ten times a second."""
        if batch.losses:
            _LOGGER.debug("aio-syslog-netflow reports losses: %s", dict(batch.losses))
        if not batch.messages:
            return
        for msg in batch.messages:
            severity = int(msg.severity) if msg.severity is not None else None
            # "message" keeps its meaning: the text after the PRI header. The library
            # keeps that text up to 1 KiB; "msg" always holds the full message part.
            body = (msg.raw if msg.raw is not None else msg.msg).strip()
            event_data = {
                "message": body,
                "source_ip": msg.source,
                "severity": severity,
                "facility": int(msg.facility) if msg.facility is not None else None,
                "hostname": msg.hostname,
                "app_name": msg.app_name,
                "msg": msg.msg,
            }
            self.hass.bus.async_fire(f"{DOMAIN}_message", event_data)
            _LOGGER.info("Received %s", event_data)

        last = batch.messages[-1]
        self.last_message = (last.raw if last.raw is not None else last.msg).strip()
        self.last_source = last.source
        self.last_severity = int(last.severity) if last.severity is not None else None

        # One state update per batch, not per message.
        for sensor in self.sensors:
            sensor.async_schedule_update_ha_state()
