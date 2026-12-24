"""Sensors of a NetFlow entry (aio-syslog-netflow option): the minute that just ended."""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfDataRate

from .const import DOMAIN
from .library_server import summary_attributes


def netflow_sensors(server, entry_id: str, name: str):
    return [TrafficSensor(server, entry_id, name), FlowsSensor(server, entry_id, name)]


class _NetFlowSensor(SensorEntity):
    _attr_should_poll = False
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, server, entry_id: str, name: str, key: str, label: str):
        self.server = server
        self._attr_name = f"{name} {label}"
        self._attr_unique_id = f"{DOMAIN}_{entry_id}_{key}"

    async def async_added_to_hass(self):
        self.server.sensors.append(self)

    async def async_will_remove_from_hass(self):
        if self in self.server.sensors:
            self.server.sensors.remove(self)


class TrafficSensor(_NetFlowSensor):
    """Average traffic of the last window, in bit/s; the busiest hosts as attributes."""

    _attr_device_class = SensorDeviceClass.DATA_RATE
    _attr_native_unit_of_measurement = UnitOfDataRate.BITS_PER_SECOND
    # Addresses of every window would fill the recorder's database.
    _unrecorded_attributes = frozenset({"top_hosts", "top_protocols", "window_start", "window_end"})

    def __init__(self, server, entry_id, name):
        super().__init__(server, entry_id, name, "traffic", "Traffic")

    @property
    def native_value(self):
        summary = self.server.last_summary
        if summary is None:
            return None
        rate = summary.bits_per_second()
        return None if rate is None else round(rate)

    @property
    def extra_state_attributes(self):
        summary = self.server.last_summary
        return None if summary is None else summary_attributes(summary)


class FlowsSensor(_NetFlowSensor):
    """Flows received in the last window."""

    _attr_icon = "mdi:swap-horizontal"
    _attr_native_unit_of_measurement = "flows/min"

    def __init__(self, server, entry_id, name):
        super().__init__(server, entry_id, name, "flows", "Flows")

    @property
    def native_value(self):
        summary = self.server.last_summary
        return None if summary is None else summary.total.flows
