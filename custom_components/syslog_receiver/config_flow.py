import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from .const import (
    DOMAIN,
    DEFAULT_HOST,
    DEFAULT_PORT,
    DEFAULT_PROTOCOL,
    DEFAULT_USE_TLS,
    DEFAULT_ALLOWED_IPS,
    DEFAULT_MIN_SEVERITY,
    DEFAULT_INSTANCE_NAME,
    DEFAULT_CERTFILE,
    DEFAULT_KEYFILE,
    MIN_SEVERITY_LEVELS,
    DEFAULT_ENCODING,
    COMMON_ENCODINGS,
    CONF_USE_AIO_SYSLOG_NETFLOW,
    DEFAULT_USE_AIO_SYSLOG_NETFLOW,
    CONF_DEVICE,
    DEVICE_NONE,
    DEVICES,
    PROTOCOL_NETFLOW,
    PROTOCOLS,
)

def validate_library_settings(data: dict) -> dict:
    """With the aio-syslog-netflow option on, check the settings the library needs.

    Returns form errors; empty when the option is off or everything is fine.
    """
    if not data.get(CONF_USE_AIO_SYSLOG_NETFLOW):
        # NetFlow and detected events come from the library alone.
        errors = {}
        if data.get("protocol") == PROTOCOL_NETFLOW:
            errors["protocol"] = "library_required"
        if data.get(CONF_DEVICE, DEVICE_NONE) != DEVICE_NONE:
            errors[CONF_DEVICE] = "library_required"
        return errors
    if data.get("encoding") == "Other…":
        # The codec is asked for on the next step and checked there.
        data = {**data, "encoding": ""}
    # Imported only when the option is on.
    from .library_server import validate

    return validate(data, {})


STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required("instance_name", default=DEFAULT_INSTANCE_NAME): str,
        vol.Required("host", default=DEFAULT_HOST): str,
        vol.Required("port", default=DEFAULT_PORT): int,
        vol.Required("protocol", default=DEFAULT_PROTOCOL): vol.In(PROTOCOLS),
        vol.Required("use_tls", default=DEFAULT_USE_TLS): bool,
        vol.Optional("certfile", default=DEFAULT_CERTFILE): cv.string,
        vol.Optional("keyfile", default=DEFAULT_KEYFILE): cv.string,
        vol.Required("allowed_ips", default=DEFAULT_ALLOWED_IPS): str,
        vol.Required("min_severity", default=DEFAULT_MIN_SEVERITY): vol.In(tuple(MIN_SEVERITY_LEVELS.keys())),
        vol.Required("enable_sensors", default=False): bool,
        vol.Optional("encoding", default=DEFAULT_ENCODING): vol.In(COMMON_ENCODINGS),
        vol.Optional(CONF_USE_AIO_SYSLOG_NETFLOW, default=DEFAULT_USE_AIO_SYSLOG_NETFLOW): bool,
        vol.Optional(CONF_DEVICE, default=DEVICE_NONE): vol.In(DEVICES),
    }
)

CUSTOM_ENCODING_SCHEMA = vol.Schema({
    vol.Required("custom_encoding"): str,
})

class SyslogConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 2

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            errors = validate_library_settings(user_input)
            if not errors and user_input.get("encoding") == "Other…":
                self._temp_user_input = user_input  # stash for next step
                return await self.async_step_custom_encoding()
            if not errors:
                return self.async_create_entry(
                    title=user_input["instance_name"],
                    data=user_input
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(STEP_USER_DATA_SCHEMA, user_input)
            if user_input is not None
            else STEP_USER_DATA_SCHEMA,
            errors=errors
        )

    async def async_step_custom_encoding(self, user_input=None):
        errors = {}
        if user_input is not None:
            encoding = user_input["custom_encoding"]
            data = self._temp_user_input
            data["encoding"] = encoding
            library_errors = validate_library_settings(data)
            if library_errors:
                # Everything else was checked on the first step.
                errors["custom_encoding"] = library_errors.get("encoding", "library_invalid_value")
            else:
                return self.async_create_entry(
                    title=data["instance_name"],
                    data=data
                )

        return self.async_show_form(
            step_id="custom_encoding",
            data_schema=CUSTOM_ENCODING_SCHEMA,
            errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        from .options_flow import SyslogOptionsFlowHandler
        return SyslogOptionsFlowHandler(config_entry)