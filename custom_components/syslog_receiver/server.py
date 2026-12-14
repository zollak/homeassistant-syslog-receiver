import asyncio
import errno
import ssl
import logging
import re
import socket
from .const import DOMAIN, MIN_SEVERITY_LEVELS

_LOGGER = logging.getLogger(__name__)

class SyslogServer:
    """Syslog server for receiving, filtering, and dispatching syslog messages over UDP or TCP."""

    def __init__(self, hass, config, options):
        """Initialize the server instance with config and optional overrides."""
        self.hass = hass
        self.config = config
        self.options = options

        self._listener = None  # Shared listener this entry is subscribed to

        # For sensor entity support
        self.sensors = []
        self.last_message = None
        self.last_source = None
        self.last_severity = None

        # Prepare SSL context if TLS is enabled
        self.ssl_context = None
        if self.__get_option("use_tls"):
            self.ssl_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            cert = self.__get_option("certfile")
            key = self.__get_option("keyfile")
            try:
                self.ssl_context.load_cert_chain(certfile=cert, keyfile=key)
            except ssl.SSLError as ex:
                _LOGGER.error("Failed to load TLS cert/key: %s", ex)
                raise

    def __get_option(self, key: str, default=None):
        """Helper to fetch option override or fallback to config."""
        return self.options.get(key, self.config.get(key, default))
        
    async def start(self):
        """Start receiving: subscribe this entry to the shared listener of its (protocol, host, port)."""
        host = self.__get_option("host", "") or ""
        port = self.__get_option("port", "")
        proto = (self.__get_option("protocol", "") or "").lower()

        # Check for malformed IPv6 link-local addresses (scope required)
        if isinstance(host, str) and host.startswith("fe80::") and "%" not in host:
            _LOGGER.error(
                "Link-local IPv6 address '%s' is missing a required interface scope (e.g. %%eth0). "
                "Binding will fail without this. Please update your host value.",
                host
            )
            raise ValueError(f"Invalid IPv6 link-local address '{host}' without scope")

        if proto == "udp":
            kind = "udp"
        elif proto in ("tcp", "tcp+tls"):
            kind = "tcp"
        else:
            raise ValueError(f"Unsupported protocol: {proto}")

        use_tls = kind == "tcp" and bool(self.__get_option("use_tls"))
        tls_id = (
            (self.__get_option("certfile"), self.__get_option("keyfile")) if use_tls else None
        )
        self._listener = await async_acquire_listener(
            self.hass, self, kind, host, int(port), self.ssl_context if use_tls else None, tls_id
        )

    async def stop(self):
        """Stop receiving: unsubscribe; the listener closes its sockets when no entry uses it."""
        listener, self._listener = getattr(self, "_listener", None), None
        if listener is not None:
            await async_release_listener(self.hass, listener, self)

    def process_message(self, data: bytes, addr):
        """Handle a received syslog packet: decode, filter, store, and fire an HA event."""
        encoding = self.__get_option("encoding", None)
        try:
            if encoding:
                message = data.decode(encoding, errors="replace").strip()
            else:
                message = data.decode(errors="replace").strip()
        except LookupError:
            _LOGGER.error("Invalid encoding '%s'. Falling back to default.", encoding)
            message = data.decode(errors="replace").strip()
        src_ip = addr[0]

        # Filter by allowed IPs
        raw_ips = self.__get_option("allowed_ips", "")
        ips = [ip.strip() for ip in raw_ips.split(",") if ip.strip()]
        if ips and src_ip not in ips:
            _LOGGER.debug(f"Ignoring message from {src_ip}")
            return

        # Parse syslog priority header (e.g., <14>) and extract severity
        m = re.match(r"<(\d+)>(.*)", message)
        if m:
            pri = int(m.group(1))
            severity = pri & 0x07
            min_level = MIN_SEVERITY_LEVELS.get(self.__get_option("min_severity", "info"), 6)
            if severity > min_level:
                return
            body = m.group(2).strip()
        else:
            severity = None
            body = message

        # Store last message for optional sensor
        self.last_message = body
        self.last_source = src_ip
        self.last_severity = severity

        # Fire event on Home Assistant event bus
        event_data = {"message": body, "source_ip": src_ip, "severity": severity}
        self.hass.bus.async_fire(f"{DOMAIN}_message", event_data)
        _LOGGER.info("Received %s", event_data)

        # Notify all registered sensors to update their state with the latest message
        for sensor in self.sensors:
            sensor.async_schedule_update_ha_state()



# --- Shared listeners ---------------------------------------------------------------------------
#
# Several config entries may use the same protocol and port (for example one entry per device on
# UDP 514, each with its own allowed IPs). Earlier versions gave every entry its own socket with
# SO_REUSEPORT. On Linux the kernel load-balances the traffic of sockets bound to the SAME address
# and port by a hash of the sender, so each entry silently received only part of the messages (a
# message could land on an entry whose allowed IPs then dropped it), and any other program or
# integration binding the same port with SO_REUSEPORT split the traffic the same way.
#
# Now:
# - entries with the same (protocol, host, port) share ONE set of sockets, and every received
#   message is handed to each of them; each entry still applies its own filters;
# - a port used by a single host value is bound exclusively (UDP: no reuse option; TCP: only
#   SO_REUSEADDR, for quick restarts), so a foreign listener on it fails with "address already in
#   use" instead of silently taking part of the traffic;
# - when entries use the same port with DIFFERENT host values (for example 0.0.0.0 and one specific
#   address), their sockets are bound in shared mode (UDP: SO_REUSEADDR; TCP: SO_REUSEADDR and
#   SO_REUSEPORT). Linux then delivers each message to the most specific address, never by hash,
#   and a message that arrives on a specific address is also handed to the entries listening on
#   all addresses, so every entry gets every message its host covers.

LISTENERS_KEY = f"{DOMAIN}_listeners"
LISTENERS_LOCK_KEY = f"{DOMAIN}_listeners_lock"
WILDCARD_HOSTS = ("", "0.0.0.0", "::")


def _bind_infos(host: str, port: int, socktype: int):
    """Resolve bind addresses; an empty host binds every interface, IPv4 and IPv6."""
    infos = socket.getaddrinfo(
        host if host else None, port,
        family=socket.AF_UNSPEC,
        type=socktype,
        proto=0,
        flags=socket.AI_PASSIVE,
    )
    # Bind each address once (getaddrinfo can repeat an address).
    seen, unique = set(), []
    for info in infos:
        key = (info[0], info[4])
        if key not in seen:
            seen.add(key)
            unique.append(info)
    return unique


def _make_socket(af, socktype, proto_num, sockaddr, has_ipv4: bool, shared: bool):
    """Create and bind a non-blocking socket."""
    sock = socket.socket(af, socktype, proto_num)
    try:
        sock.setblocking(False)
        if socktype == socket.SOCK_STREAM or shared:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if socktype == socket.SOCK_STREAM and shared and hasattr(socket, "SO_REUSEPORT"):
            # TCP listeners on a wildcard and a specific address of the same port can only coexist
            # with SO_REUSEPORT; they never share one address here, so nothing is load-balanced.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        if af == socket.AF_INET6 and hasattr(socket, "IPV6_V6ONLY"):
            # If this entry binds an IPv4 socket as well, keep the IPv6 one IPv6-only so the two do
            # not collide; a lone IPv6 socket (host "::") stays dual-stack and accepts IPv4 too.
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1 if has_ipv4 else 0)
        sock.bind(sockaddr)
    except Exception:
        sock.close()
        raise
    return sock


def _is_ipv4(addr) -> bool:
    host = addr[0] if addr else ""
    return "." in host  # plain IPv4, or IPv4-mapped IPv6 (::ffff:a.b.c.d)


class SharedListener:
    """One set of sockets for a (protocol, host, port), fanning messages out to every subscriber."""

    def __init__(self, registry: dict, kind: str, host: str, port: int, ssl_context, tls_id):
        self.registry = registry
        self.kind = kind
        self.host = host
        self.port = port
        self.ssl_context = ssl_context
        self.tls_id = tls_id
        self.shared = False
        self.subscribers = []
        self.transports = []  # UDP transports
        self.servers = []     # TCP servers

    @property
    def key(self):
        return (self.kind, self.host, self.port)

    def describe(self) -> str:
        return f"{self.kind.upper()} {self.host or '*'}:{self.port}"

    def covers(self, addr) -> bool:
        """True if this listener's host means "all addresses" for the sender's IP family."""
        if self.host == "":
            return True
        if self.host == "0.0.0.0":
            return _is_ipv4(addr)
        if self.host == "::":
            return True  # dual-stack: a lone "::" socket accepts IPv4 as well
        return False

    def siblings(self):
        return [
            other for other in self.registry.values()
            if other is not self and other.kind == self.kind and other.port == self.port
        ]

    async def start(self, shared: bool):
        loop = asyncio.get_running_loop()
        self.shared = shared
        socktype = socket.SOCK_DGRAM if self.kind == "udp" else socket.SOCK_STREAM
        infos = _bind_infos(self.host, self.port, socktype)
        if not infos:
            raise ValueError(f"Cannot bind {self.describe()}: no usable address found")
        has_ipv4 = any(info[0] == socket.AF_INET for info in infos)
        _LOGGER.debug("Binding %s on %s (shared=%s)", self.describe(), [info[4] for info in infos], shared)

        in_use = []
        for af, st, proto_num, _, sockaddr in infos:
            try:
                sock = _make_socket(af, st, proto_num, sockaddr, has_ipv4, shared)
            except OSError as ex:
                if ex.errno == errno.EADDRINUSE:
                    in_use.append(sockaddr)
                _LOGGER.warning("Could not bind %s %s: %s", self.kind.upper(), sockaddr, ex)
                continue
            try:
                if self.kind == "udp":
                    transport, _ = await loop.create_datagram_endpoint(
                        lambda: SyslogUDPProtocol(self), sock=sock
                    )
                    self.transports.append(transport)
                else:
                    server = await asyncio.start_server(
                        self.handle_tcp, sock=sock, ssl=self.ssl_context
                    )
                    self.servers.append(server)
            except Exception as ex:
                sock.close()
                _LOGGER.warning("Could not start %s listener on %s: %s", self.kind.upper(), sockaddr, ex)
                continue
            _LOGGER.debug("Started %s listener on %s", self.kind.upper(), sockaddr)

        if not self.transports and not self.servers:
            if in_use:
                _LOGGER.error(
                    "%s is already in use by another program or integration. The syslog receiver no "
                    "longer shares a port with other programs through SO_REUSEPORT, because the kernel "
                    "then splits the messages between the listeners. Free the port, or use another "
                    "port here.",
                    self.describe(),
                )
            raise ValueError(f"Could not bind any socket for {self.describe()}")

    def dispatch(self, data: bytes, addr):
        """Give one message to every entry whose host covers it; each applies its own filters."""
        targets = list(self.subscribers)
        for other in self.siblings():
            if other.covers(addr):
                targets.extend(other.subscribers)
        for subscriber in targets:
            try:
                subscriber.process_message(data, addr)
            except Exception:
                _LOGGER.exception("Error processing a message from %s", addr)

    async def handle_tcp(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """Handle a TCP client: receive lines and dispatch them."""
        addr = writer.get_extra_info("peername")
        try:
            while data := await reader.readline():
                self.dispatch(data, addr)
        except Exception:
            _LOGGER.exception("TCP error from %s", addr)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def close(self):
        for transport in self.transports:
            transport.close()
        if self.transports:
            # A UDP transport releases its socket on the next loop iteration; wait for it, so an
            # entry reload can bind the same port again right away.
            await asyncio.sleep(0)
        self.transports.clear()
        for server in self.servers:
            server.close()
            await server.wait_closed()
        self.servers.clear()


def _registry(hass):
    listeners = hass.data.setdefault(LISTENERS_KEY, {})
    lock = hass.data.get(LISTENERS_LOCK_KEY)
    if lock is None:
        lock = hass.data[LISTENERS_LOCK_KEY] = asyncio.Lock()
    return listeners, lock


async def async_acquire_listener(hass, subscriber, kind, host, port, ssl_context, tls_id):
    """Subscribe to the listener for (kind, host, port), starting it if needed."""
    listeners, lock = _registry(hass)
    key = (kind, host, port)
    async with lock:
        listener = listeners.get(key)
        if listener is None:
            listener = SharedListener(listeners, kind, host, port, ssl_context, tls_id)
            siblings = listener.siblings()
            # Another host value on the same port: every socket of that port goes to shared mode.
            # A sibling bound exclusively is rebound first (a moment without a socket, at setup).
            for other in siblings:
                if not other.shared:
                    _LOGGER.info(
                        "%s and %s use the same port: rebinding %s in shared mode",
                        other.describe(), listener.describe(), other.describe(),
                    )
                    await other.close()
                    await other.start(shared=True)
            await listener.start(shared=bool(siblings))
            listeners[key] = listener
        elif listener.tls_id != tls_id:
            raise ValueError(
                f"{listener.describe()} is already used by another syslog receiver entry with a "
                "different TLS setting or certificate; entries sharing a TCP port need the same TLS setup"
            )
        listener.subscribers.append(subscriber)
        _LOGGER.debug("%s: %d subscriber(s)", listener.describe(), len(listener.subscribers))
        return listener


async def async_release_listener(hass, listener, subscriber):
    """Unsubscribe; close the listener when nobody uses it any more."""
    listeners, lock = _registry(hass)
    async with lock:
        if subscriber in listener.subscribers:
            listener.subscribers.remove(subscriber)
        if not listener.subscribers:
            if listeners.get(listener.key) is listener:
                del listeners[listener.key]
            await listener.close()


class SyslogUDPProtocol(asyncio.DatagramProtocol):
    """UDP protocol implementation for the asyncio loop."""

    def __init__(self, listener: SharedListener):
        super().__init__()
        self.listener = listener

    def datagram_received(self, data: bytes, addr):
        """Hand each UDP packet to the shared listener."""
        self.listener.dispatch(data, addr)
