"""Optional receiver built on the aio-syslog-netflow library.

Used only when an entry has the option "use_aio_syslog_netflow" switched on. It
offers the same interface as SyslogServer in server.py (start, stop, sensors,
last_message, last_source, last_severity) and fires the same event, so the
sensor and every automation keep working. Without the option, server.py is used
exactly as before and this module is never imported.

What the library adds: one port shared with other integrations that use the
library (each receives only the senders it allows), RFC 6587 octet counting and
NUL framing on TCP, a bound on message size, RFC 5424 and RFC 3164 parsing,
certificate reload without a restart, and loss and health counters. On top of
that, two things server.py cannot do:

- Detected events: with a device type set, the device's lines are read into
  fields and the library's rules for that device fire `syslog_receiver_detected`
  for logins, internet connection lost and back, VPN, changed settings and more.
- NetFlow: with the protocol "NetFlow", the entry receives flows (v5, v9, IPFIX)
  instead of syslog and sums them per minute into traffic sensors.
"""

from __future__ import annotations

from datetime import timedelta
import logging

import aio_syslog_netflow as asnf
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from .const import (
    DEVICE_NONE,
    DOMAIN,
    EVENT_DETECTED,
    MIN_SEVERITY_LEVELS,
    NETFLOW_WINDOW_SECONDS,
    PROTOCOL_NETFLOW,
)

_LOGGER = logging.getLogger(__name__)

# Codecs Python reads ASCII-compatible: the library needs that for the syslog
# header. "utf-8" itself means "no extra codec", since UTF-8 is always tried first.
_UTF8_NAMES = {"utf-8", "utf8", "utf_8"}

#: The devices the library reads, by the name of its parser.
PARSERS = {
    parser.name: parser
    for parser in (
        asnf.parsers.SOPHOS_SFOS,
        asnf.parsers.PF_FIREWALL,
        asnf.parsers.UNIFI,
        asnf.parsers.OPENWRT,
        asnf.parsers.MIKROTIK,
        asnf.parsers.LINUX_FIREWALL,
    )
}

#: Detected events reach the logbook, the recorder and notifications: a bounded
#: sample of the text.
MAX_EVENT_MESSAGE = 500
#: Hosts and protocols kept in the traffic sensor's attributes.
TOP_COUNT = 5
#: Held-back events and idle groups are handled this often.
HOUSEKEEPING = timedelta(seconds=30)


def _get(config, options, key, default=None):
    """Option override, or the value from the config entry."""
    return options.get(key, config.get(key, default))


def is_netflow(config, options) -> bool:
    return (_get(config, options, "protocol", "") or "").lower() == PROTOCOL_NETFLOW.lower()


def build_spec(config, options) -> asnf.ListenerSpec:
    """The port this entry listens on, as the library describes it."""
    host = (_get(config, options, "host", "") or "").strip()
    port = int(_get(config, options, "port"))
    protocol = (_get(config, options, "protocol", "") or "").lower()
    # An empty host means every address, IPv4 and IPv6, as in server.py.
    bind = host or None

    if protocol == PROTOCOL_NETFLOW.lower():
        return asnf.ListenerSpec(asnf.Transport.UDP, port, asnf.Payload.NETFLOW, bind=bind)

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
    return asnf.ListenerSpec(transport, port, bind=bind, tls=tls)


def _sources(config, options) -> list[str]:
    raw_ips = _get(config, options, "allowed_ips", "") or ""
    return [ip.strip() for ip in raw_ips.split(",") if ip.strip()]


def parser_for(config, options):
    """The library's parser for the entry's device, or None."""
    if is_netflow(config, options):
        return None
    return PARSERS.get(_get(config, options, "device", DEVICE_NONE) or DEVICE_NONE)


def build_subscription(config, options, owner: str, on_batch, on_flows=None) -> asnf.Subscription:
    """What this entry wants from the port: its senders, and for syslog severity and codec."""
    if is_netflow(config, options):
        return asnf.Subscription(
            owner,
            _sources(config, options),
            on_flows=on_flows,
            netflow=asnf.NetFlowFilter([5, 9, 10]),
        )
    min_severity = MIN_SEVERITY_LEVELS.get(_get(config, options, "min_severity", "info"), 6)
    encoding = (_get(config, options, "encoding", "") or "").strip()
    legacy = None if not encoding or encoding.lower() in _UTF8_NAMES else encoding
    parser = parser_for(config, options)
    return asnf.Subscription(
        owner,
        _sources(config, options),
        on_batch,
        max_severity=min_severity,
        include_no_pri=True,  # as server.py: a line without PRI passes with severity None
        keep_raw=True,
        legacy_encoding=legacy,
        parser=parser,
        # Detected events go to the logbook and notifications: no terminal
        # escapes or bidirectional controls from the device there.
        strip_control=parser is not None,
    )


def validate(config, options) -> dict[str, str]:
    """Check the settings without binding; map errors to the form's fields."""
    errors: dict[str, str] = {}
    if not _sources(config, options):
        errors["allowed_ips"] = "library_allowed_ips_required"
        return errors
    try:
        build_spec(config, options).validate()
        build_subscription(
            config, options, f"{DOMAIN}.validate", lambda batch: None, lambda batch: None
        ).validate()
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
    """Receives syslog or NetFlow through aio-syslog-netflow."""

    def __init__(self, hass, config, options, entry_id: str):
        self.hass = hass
        self.config = config
        self.options = options
        self.entry_id = entry_id
        self.netflow = is_netflow(config, options)
        self.instance_name = _get(config, options, "instance_name", "")

        self._handle = None
        self._unsubs = []

        # For sensor entity support, as in SyslogServer
        self.sensors = []
        self.last_message = None
        self.last_source = None
        self.last_severity = None

        # Detected events (syslog with a device type)
        parser = parser_for(config, options)
        self.detector = asnf.EventDetector(parser.rules) if parser is not None else None
        self.parser_name = parser.name if parser is not None else None
        # Rules matched against real lines of the device; the others follow its
        # documentation or source and are marked, so automations can leave them out.
        self.rules_checked = parser.rules_checked if parser is not None else frozenset()

        # NetFlow: one aggregator, rotated every window into `last_summary`
        self.aggregator = asnf.FlowAggregator(max_pairs=1024, max_hosts=512) if self.netflow else None
        self.last_summary: asnf.FlowSummary | None = None
        self._templates = Store(hass, 1, f"{DOMAIN}.{entry_id}.netflow_templates") if self.netflow else None

    async def start(self):
        """Subscribe this entry to the library's listener for its port."""
        spec = build_spec(self.config, self.options)
        subscription = build_subscription(
            self.config, self.options, f"{DOMAIN}.{self.entry_id}", self._on_batch, self._on_flows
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

        if self.netflow:
            # NetFlow v9 and IPFIX need the exporter's templates, which it sends only
            # every few minutes: keep them, so flows are read right after a restart.
            try:
                if saved := await self._templates.async_load():
                    self._handle.import_templates(saved)
            except Exception:  # a damaged file must not stop reception
                _LOGGER.warning("Could not load the saved NetFlow templates", exc_info=True)
            self._unsubs.append(
                async_track_time_interval(
                    self.hass, self._rotate, timedelta(seconds=NETFLOW_WINDOW_SECONDS)
                )
            )
        if self.detector is not None:
            self._unsubs.append(
                async_track_time_interval(self.hass, self._housekeeping, HOUSEKEEPING)
            )

        async def _on_stop(_event):
            # The listener is gone once it fired: do not remove it again.
            self._unsubs.remove(remove_stop)
            await self.stop()

        # Home Assistant does not unload entries when it stops: close here, so the
        # last batch is delivered and TCP/TLS senders see an orderly close.
        remove_stop = self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_stop)
        self._unsubs.append(remove_stop)

    async def stop(self):
        """Close the subscription; the library frees the port when nobody uses it."""
        unsubs, self._unsubs = self._unsubs, []
        for unsub in unsubs:
            unsub()
        handle, self._handle = self._handle, None
        if handle is not None:
            await handle.close()
            if self._templates is not None:
                try:
                    await self._templates.async_save(handle.export_templates())
                except Exception:
                    _LOGGER.warning("Could not save the NetFlow templates", exc_info=True)

    def stats(self):
        """The library's counters for this entry (no addresses), for diagnostics or logs."""
        return None if self._handle is None else self._handle.stats()

    # --- syslog ---------------------------------------------------------------------------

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
            if self.parser_name is not None:
                # The device's values by name, as the library's device pages list them.
                event_data["fields"] = dict(msg.fields)
            self.hass.bus.async_fire(f"{DOMAIN}_message", event_data)
            _LOGGER.info("Received %s", event_data)

        last = batch.messages[-1]
        self.last_message = (last.raw if last.raw is not None else last.msg).strip()
        self.last_source = last.source
        self.last_severity = int(last.severity) if last.severity is not None else None

        if self.detector is not None:
            self._fire_detected(self.detector.feed(batch))

        # One state update per batch, not per message.
        for sensor in self.sensors:
            sensor.async_schedule_update_ha_state()

    def _fire_detected(self, events) -> None:
        for event in events:
            sample = event.sample
            self.hass.bus.async_fire(
                EVENT_DETECTED,
                {
                    "entry_id": self.entry_id,
                    "instance_name": self.instance_name,
                    "device": self.parser_name,
                    "rule": event.rule,
                    "key": event.key,
                    "state": event.state,
                    "previous": event.previous,
                    "count": event.count,
                    # Text the device logged may have set the values: a hint, not proof.
                    "ambiguous": event.ambiguous,
                    "checked": event.rule in self.rules_checked,
                    "source_ip": sample.source,
                    "hostname": sample.hostname,
                    "message": sample.msg[:MAX_EVENT_MESSAGE],
                },
            )

    @callback
    def _housekeeping(self, _now=None) -> None:
        # Changes of state the rules' rate limit held back, and groups with nothing
        # left to count, as the library's integration guide asks.
        self._fire_detected(self.detector.due())
        self.detector.prune()

    # --- NetFlow --------------------------------------------------------------------------

    def _on_flows(self, batch: asnf.FlowBatch) -> None:
        """Called by the library in the event loop: count only."""
        self.aggregator.add(batch)

    @callback
    def _rotate(self, _now=None) -> None:
        """Close the window: the sensors show the minute that just ended."""
        self.last_summary = self.aggregator.rotate()
        for sensor in self.sensors:
            sensor.async_schedule_update_ha_state()


def summary_attributes(summary: asnf.FlowSummary) -> dict:
    """The busiest hosts and protocols of a window, for a sensor's attributes."""
    return {
        "window_start": summary.start,
        "window_end": summary.end,
        "bytes": summary.total.bytes,
        "packets": summary.total.packets,
        # Something was lost and never came: a dip may not be real.
        "incomplete": summary.incomplete,
        "top_hosts": [
            {"address": host.address, "bytes_out": host.bytes_out, "bytes_in": host.bytes_in}
            for host in summary.top_hosts(TOP_COUNT)
        ],
        "top_protocols": [
            {"protocol": entry.name, "bytes": entry.bytes}
            for entry in summary.protocols[:TOP_COUNT]
        ],
    }
