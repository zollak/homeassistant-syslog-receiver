"""Tests for the optional aio-syslog-netflow receiver; the option-off case checks server.py is unchanged."""
import asyncio, socket
from datetime import timedelta
import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.syslog_receiver.const import DOMAIN

BASE = {
    "instance_name": "t", "host": "127.0.0.1", "protocol": "UDP", "use_tls": False,
    "certfile": "", "keyfile": "", "allowed_ips": "127.0.0.1", "min_severity": "info",
    "enable_sensors": True, "encoding": "utf-8",
}

async def setup(hass, data):
    entry = MockConfigEntry(domain=DOMAIN, data=data, version=2)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry

def capture(hass, event_type=f"{DOMAIN}_message"):
    """Collect events in the loop (a plain lambda would run in a thread, out of order)."""
    events = []
    hass.bus.async_listen(event_type, callback(lambda e: events.append(e.data)))
    return events

async def wait_for(events, n, timeout=3):
    for _ in range(int(timeout / 0.05)):
        if len(events) >= n:
            return
        await asyncio.sleep(0.05)

def send_udp(port, *lines):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for line in lines:
            s.sendto(line.encode(), ("127.0.0.1", port))

LINE = "<13>Dec 16 21:00:00 router app[1]: hello world"
DEBUG = "<15>Dec 16 21:00:00 router app[1]: debug line"

@pytest.mark.parametrize("use_lib", [False, True])
async def test_udp_event_same_shape(hass: HomeAssistant, port, use_lib):
    events = capture(hass)
    entry = await setup(hass, {**BASE, "port": port, "use_aio_syslog_netflow": use_lib})
    send_udp(port, LINE, DEBUG)
    await wait_for(events, 1)
    await asyncio.sleep(0.3)
    await hass.async_block_till_done()
    assert len(events) == 1, events
    ev = events[0]
    assert ev["message"] == "Dec 16 21:00:00 router app[1]: hello world"
    assert ev["source_ip"] == "127.0.0.1"
    assert ev["severity"] == 5
    if use_lib:
        assert ev["hostname"] == "router" and ev["app_name"] == "app" and ev["msg"] == "hello world"
        assert ev["facility"] == 1
    else:
        assert set(ev) == {"message", "source_ip", "severity"}
    state = [s for s in hass.states.async_all("sensor")]
    assert state and state[0].state == ev["message"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    # port free again
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", port))

async def test_allowed_ips_filter(hass, port):
    events = capture(hass)
    await setup(hass, {**BASE, "port": port, "allowed_ips": "10.0.0.1", "use_aio_syslog_netflow": True})
    send_udp(port, LINE)
    await asyncio.sleep(0.5)
    assert events == []

async def test_two_entries_one_port(hass, port):
    events = capture(hass)
    a = await setup(hass, {**BASE, "port": port, "use_aio_syslog_netflow": True})
    b = await setup(hass, {**BASE, "instance_name": "u", "port": port, "use_aio_syslog_netflow": True, "min_severity": "debug"})
    send_udp(port, LINE, DEBUG)
    await wait_for(events, 3)
    await asyncio.sleep(0.3)
    assert len(events) == 3
    assert await hass.config_entries.async_unload(a.entry_id)
    events.clear()
    send_udp(port, DEBUG)
    await wait_for(events, 1)
    assert len(events) == 1
    assert await hass.config_entries.async_unload(b.entry_id)

async def test_tcp_octet_counting_and_lf(hass, port):
    events = capture(hass)
    tcp_port = port
    await setup(hass, {**BASE, "port": tcp_port, "protocol": "TCP", "use_aio_syslog_netflow": True})
    r, w = await asyncio.open_connection("127.0.0.1", tcp_port)
    framed = LINE.encode()
    w.write(str(len(framed)).encode() + b" " + framed)
    w.write(b"<13>Dec 16 21:00:01 router app[1]: second\n")
    await w.drain()
    await wait_for(events, 2)
    w.close()
    msgs = [e["msg"] for e in events]
    assert msgs == ["hello world", "second"], events

async def test_legacy_encoding(hass, port):
    events = capture(hass)
    await setup(hass, {**BASE, "port": port, "encoding": "latin1", "use_aio_syslog_netflow": True})
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto("<13>Dec 16 21:00:00 router app: Grüße".encode("latin1"), ("127.0.0.1", port))
    await wait_for(events, 1)
    assert events[0]["msg"] == "Grüße"

async def test_mixed_entries_on_one_port_fail_cleanly(hass, port):
    await setup(hass, {**BASE, "port": port})
    entry = MockConfigEntry(domain=DOMAIN, data={**BASE, "port": port, "use_aio_syslog_netflow": True}, version=2)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)

async def test_config_flow(hass, port):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {**BASE, "port": port, "allowed_ips": "", "use_aio_syslog_netflow": True})
    assert r["type"] == "form" and r["errors"] == {"allowed_ips": "library_allowed_ips_required"}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {**BASE, "port": port, "host": "nonsense", "use_aio_syslog_netflow": True})
    assert r["type"] == "form" and r["errors"] == {"host": "library_invalid_value"}, r["errors"]
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {**BASE, "port": port, "encoding": "Other…", "use_aio_syslog_netflow": True})
    assert r["step_id"] == "custom_encoding"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"custom_encoding": "utf-16"})
    assert r["type"] == "form" and r["errors"] == {"custom_encoding": "library_invalid_value"}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"custom_encoding": "cp1252"})
    assert r["type"] == "create_entry", r
    assert r["data"]["encoding"] == "cp1252"

async def test_config_flow_option_off_unchanged(hass, port):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {**BASE, "port": port, "allowed_ips": ""})
    assert r["type"] == "create_entry"
    assert r["data"]["use_aio_syslog_netflow"] is False

async def test_options_flow(hass, port):
    entry = await setup(hass, {**BASE, "port": port})
    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {**BASE, "port": port, "allowed_ips": "", "use_aio_syslog_netflow": True})
    assert r["errors"] == {"allowed_ips": "library_allowed_ips_required"}
    r = await hass.config_entries.options.async_configure(r["flow_id"], {**BASE, "port": port, "use_aio_syslog_netflow": True})
    assert r["type"] == "create_entry"

async def test_stop_closes_cleanly(hass, port, caplog):
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP
    entry = await setup(hass, {**BASE, "port": port, "use_aio_syslog_netflow": True})
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", port))
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert "Unable to remove" not in caplog.text
    assert "Error" not in caplog.text

async def test_different_hosts_same_port(hass, port):
    events = capture(hass)
    await setup(hass, {**BASE, "port": port, "host": "0.0.0.0", "use_aio_syslog_netflow": True})
    entry = MockConfigEntry(domain=DOMAIN, data={**BASE, "instance_name": "u", "port": port, "host": "127.0.0.1", "use_aio_syslog_netflow": True}, version=2)
    entry.add_to_hass(hass)
    # With the option on, entries on one port need the same host: refused with a clear error.
    assert not await hass.config_entries.async_setup(entry.entry_id)
    send_udp(port, LINE)
    await wait_for(events, 1)
    assert len(events) == 1


# --- NetFlow and detected events (aio-syslog-netflow 1.5) ---------------------------------

import struct
import time

from pytest_homeassistant_custom_component.common import async_fire_time_changed
from homeassistant.util import dt as dt_util


def v5_export(records, sequence=0):
    """A NetFlow v5 datagram of (src, dst, protocol, packets, bytes) records."""
    now = int(time.time())
    header = struct.pack("!HHIIIIBBH", 5, len(records), 10_000, now, 0, sequence, 0, 0, 0)
    body = b""
    for src, dst, proto, packets, octets in records:
        body += struct.pack(
            "!4s4s4sHHIIIIHHBBBBHHBBH",
            socket.inet_aton(src), socket.inet_aton(dst), socket.inet_aton("0.0.0.0"),
            1, 2, packets, octets, 9_000, 9_500, 50_000, 443, 0, 0x18, proto, 0, 0, 0, 24, 24, 0,
        )
    return header + body


async def test_netflow_entry_sensors(hass, port):
    entry = await setup(hass, {**BASE, "port": port, "protocol": "NetFlow", "use_aio_syslog_netflow": True})
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(
            v5_export([("192.0.2.10", "198.51.100.20", 6, 10, 6000), ("192.0.2.11", "198.51.100.20", 17, 2, 1500)]),
            ("127.0.0.1", port),
        )
    server = hass.data[DOMAIN][entry.entry_id]
    assert server.netflow
    await asyncio.sleep(0.5)  # the library delivers at most ten times a second
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    flows = hass.states.get("sensor.t_flows")
    traffic = hass.states.get("sensor.t_traffic")
    assert flows is not None and traffic is not None, [s.entity_id for s in hass.states.async_all()]
    assert flows.state == "2"
    assert traffic.attributes["bytes"] == 7500
    top = traffic.attributes["top_hosts"][0]
    assert top["address"] == "198.51.100.20" and top["bytes_in"] == 7500
    assert {p["protocol"] for p in traffic.attributes["top_protocols"]} == {"TCP", "UDP"}
    assert traffic.attributes["unit_of_measurement"] == "bit/s"
    assert int(traffic.state) > 0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_netflow_needs_library_option(hass, port):
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {**BASE, "port": port, "protocol": "NetFlow"})
    assert r["errors"] == {"protocol": "library_required"}
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {**BASE, "port": port, "device": "openwrt"})
    assert r["errors"] == {"device": "library_required"}
    r = await hass.config_entries.flow.async_configure(
        r["flow_id"], {**BASE, "port": port, "protocol": "NetFlow", "use_aio_syslog_netflow": True}
    )
    assert r["type"] == "create_entry"


DROPBEAR_LOGIN = "<86>Dec 24 12:00:00 dropbear[2811]: Password auth succeeded for 'root' from 192.0.2.10:50122"


async def test_detected_event_openwrt(hass, port):
    detected = capture(hass, "syslog_receiver_detected")
    events = capture(hass)
    await setup(hass, {**BASE, "port": port, "device": "openwrt", "use_aio_syslog_netflow": True})
    send_udp(port, DROPBEAR_LOGIN)
    await wait_for(detected, 1)
    assert len(detected) == 1, (detected, events)
    ev = detected[0]
    assert ev["rule"] == "ssh_login" and ev["device"] == "openwrt"
    assert ev["source_ip"] == "127.0.0.1" and "Password auth succeeded" in ev["message"]
    assert ev["ambiguous"] is False and ev["checked"] is True
    # The message event carries the device's fields too.
    assert events and events[0]["fields"].get("event") == "login"


async def test_no_device_no_detected_events(hass, port):
    detected = capture(hass, "syslog_receiver_detected")
    events = capture(hass)
    await setup(hass, {**BASE, "port": port, "use_aio_syslog_netflow": True})
    send_udp(port, DROPBEAR_LOGIN)
    await wait_for(events, 1)
    await asyncio.sleep(0.3)
    assert detected == [] and "fields" not in events[0]
