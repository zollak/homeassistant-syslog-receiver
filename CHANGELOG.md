# Changelog

## [1.3.0] - 2026-12-14

### Fixed
- **Messages silently split between listeners on the same port** - Refs [#7](https://github.com/zollak/homeassistant-syslog-receiver/issues/7).
  Every entry bound its own socket with `SO_REUSEPORT`. On Linux the kernel then spreads the traffic of
  sockets on the same address and port by a hash of the sender, so with two entries on one port (for example
  one per device on UDP 514) each entry received only part of the messages, and a message could land on an
  entry whose allowed IPs dropped it. Any other program or integration binding the port with `SO_REUSEPORT`
  split the traffic the same way. Measured on Linux with 40 messages from different senders: 23 and 17
  instead of 40 and 40.

### Changed
- Entries with the same protocol, host and port now share one listener, and every message is handed to each
  of them; each entry still applies its own allowed IPs and minimum severity.
- `SO_REUSEPORT` is no longer used for a port with a single host value. Another program that tries to listen
  on the same port now fails with "address already in use" instead of silently taking part of the messages,
  and if the port is taken first, this integration logs a clear error.
- Entries using the same port with different host values (for example `0.0.0.0` and one specific address)
  keep working: those sockets are bound in shared mode, Linux delivers each message to the most specific
  address, and messages arriving on a specific address are also handed to the entries listening on all
  addresses.
- Entries sharing a TCP port must use the same TLS settings; a mismatch is refused with an error.
- When the host is empty (all interfaces), the IPv6 socket is IPv6-only next to the IPv4 one, so the two no
  longer collide; a lone `::` stays dual-stack as before.

## [1.2.1] - 2025-07-23

### Fixed
- Fix async_migrate_entry logic that handling the config entry migration

## [1.2.0] - 2025-07-23 (formerly v1.1.3)

### Added
- New feature: Added configurable message encoding (UTF-8, Latin1, Windows-1252, etc.) - Closes [#4](https://github.com/zollak/homeassistant-syslog-receiver/issues/4). Thanks for @copydog the baseline idea and code.
- Support for custom encodings via "Other..." option in configuration
- Encoding is now stored per instance and used during decoding
- Update comments in source code
- Add TLS Certificate Setup and Configurable Encoding Support sections in to the README.md file

### Fixed
- Minor fixes for config flow stability and migration handling
- Prevent binding error on IPv6 link-local address without scope

## [1.1.2] - 2025-07-08

### Added
- Track Download counts in HACS
- Combine validation workflows for HACS

## [1.1.1] - 2025-07-08

### Added
- More error validation which:
  * Checks if `getaddrinfo()` returns empty result list.
  * Fails early with a clear error if no address is returned for binding.
  * Retains all original debug logs and functionality.
  * Makes the system safer against silent misconfiguration (especially in Docker, MacVLAN, or IPv6-only contexts).

## [1.1.0] - 2025-07-08

### Added
- IPv6 support

## [1.1.0-beta6] - 2025-07-07

### Fixed
- Always use options before config - Thanks for @ivanfmartinez the [#PR2](https://github.com/zollak/homeassistant-syslog-receiver/pull/2)

## [1.1.0-beta5] - 2025-07-02

### Added
- More logs in debug mode
- More usage examples

### Fixed
- Force the listener to bind on all available interfaces (IPv4 + IPv6)
- Syslog receiver instance is only created if a socket was bound successfully — which avoids silent failures and confusion.

## [1.1.0-beta4] - 2025-07-01

### Fixed
- Fix protocol check

## [1.1.0-beta3] - 2025-07-01

### Added
- Added protocol check

## [1.1.0-beta2] - 2025-07-01

### Fixed
- Fix unload multiple platforms

## [1.1.0-beta] - 2025-07-01

### Added
- **IPv6**: bind on IPv6/dual‐stack sockets for UDP & TCP

## [1.0.9] - 2025-06-09

Same as v1.0.8.  
First release in HACS.

## [1.0.8] - 2025-06-08

### Fixed
Fixed hacs.jason with removed country.

## [1.0.7] - 2025-05-18

### Added
- Added English translation
- Added validation for HACS
- Added hassfest validation 

## [1.0.6] - 2025-05-15

### Added
- Detailed README for example configuration, storage considerations, etc.

### Fixed
- TLS feature has fixed. Extend with certificate handling.

## [1.0.5] - 2025-05-15

### Added
- Reworked the integration for multiple instances and per-device naming.

You can now create one integration per device/protocol, name each entry (e.g. “NAS UDP” vs “Firewall TCP-TLS”), and have separate sensors.

## [1.0.4] - 2025-05-14

First working version, but for 1 instance

### Fixed
- all bug fixed that caused error during configuration, reconfiguration, reload service

## [1.0.3] - 2025-05-14

### Added
- Initial release of Syslog Receiver integration
- Support for UDP and TCP (with optional TLS) syslog input
- Configurable source IP and severity filters
- Event bus firing on received messages for automation triggers
- Optional sensor entities for last received message
- Full UI-based configuration and options flows
- Debug and error logging for troubleshooting

## [1.0.1] - 2025-05-13

### Added
- **`create_sensor` option**: Added a configuration option to allow users to store incoming syslog messages in a Home Assistant sensor (`sensor.syslog_receiver`). This option is useful for keeping the latest syslog message available for automations or UI, but may lead to database bloat if many messages are received.
- **Severity filtering**: Added the ability to filter syslog messages by severity level. The integration will now only process messages with severity levels 0–3 (critical or higher) by default.
- **IP filtering**: Introduced IP filtering for incoming syslog messages. The integration now checks if the sender's IP is allowed (configured via `allowed_ips`), rejecting messages from non-allowed IPs.

### Changed
- **Syslog message handling**: 
  - Syslog messages are now conditionally stored in a sensor if the `create_sensor` option is enabled, otherwise, they are only fired as events.
  - If `create_sensor` is enabled, the syslog messages will be stored as the state of `sensor.syslog_receiver`, which allows the latest message to be accessed for automations or dashboards.
  
### Fixed
- **Graceful server shutdown**: The `stop()` method is retained to ensure the syslog listener server is properly stopped when Home Assistant is unloaded or shut down. This method ensures the server is closed and resources are freed up.
