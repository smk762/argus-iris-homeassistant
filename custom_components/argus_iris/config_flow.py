"""Config flow for Argus Iris."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .api import (
    IrisAuthError,
    IrisClient,
    IrisConnectionError,
    IrisNotIrisError,
    IrisTokenUnsetError,
    IrisUnknownSurfaceError,
    normalize_broker_url,
)
from .const import CONF_TOKEN, CONF_URL, DOMAIN

_LOGGER = logging.getLogger(__name__)

_URL = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
_TOKEN = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class ArgusIrisConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for a broker URL and an optional caller token."""

    VERSION = 1

    def __init__(self) -> None:
        self._url: str | None = None
        self._token: str | None = None
        self._broker_version = ""
        self._addon = ""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Collect the broker URL and, when the user wants actions later, the caller token."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._check(user_input.get(CONF_URL, ""), user_input.get(CONF_TOKEN))
            if not errors and self._url is not None:
                await self.async_set_unique_id(self._url)
                self._abort_if_unique_id_configured()
                return await self.async_step_confirm()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_URL): _URL,
                    vol.Optional(CONF_TOKEN): _TOKEN,
                }
            ),
            errors=errors,
        )

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the broker version from /health before creating the entry."""
        if user_input is not None and self._url is not None:
            data = {CONF_URL: self._url}
            if self._token:
                data[CONF_TOKEN] = self._token
            return self.async_create_entry(title=_title(self._url), data=data)
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            description_placeholders={"version": self._broker_version, "url": self._url or ""},
        )

    async def async_step_hassio(self, discovery_info: HassioServiceInfo) -> ConfigFlowResult:
        """The broker add-on announced itself. Offer it; never set it up unasked."""
        config = discovery_info.config
        token = config.get("token")
        try:
            url = normalize_broker_url(f"http://{config['host']}:{config['port']}")
        except (KeyError, ValueError):
            return self.async_abort(reason="cannot_connect")
        await self.async_set_unique_id(url)
        # Already set up: take the add-on's token if it made a new one.
        self._abort_if_unique_id_configured(updates={CONF_TOKEN: token} if isinstance(token, str) and token else None)
        if await self._check(url, token):
            return self.async_abort(reason="cannot_connect")
        self._addon = discovery_info.name
        self.context["title_placeholders"] = {"name": discovery_info.name}
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask before setting up the add-on's broker."""
        if user_input is not None and self._url is not None:
            data = {CONF_URL: self._url}
            if self._token:
                data[CONF_TOKEN] = self._token
            return self.async_create_entry(title=self._addon or _title(self._url), data=data)
        return self.async_show_form(
            step_id="hassio_confirm",
            description_placeholders={"addon": self._addon, "version": self._broker_version},
        )

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        """A broker advertised itself on the network. Offer it; the user confirms before anything is set up."""
        address = discovery_info.ip_address
        host = f"[{address}]" if address.version == 6 else str(address)
        try:
            url = normalize_broker_url(f"http://{host}:{discovery_info.port}")
        except ValueError:
            return self.async_abort(reason="cannot_connect")
        # A broker set up by hand is stored under the name the user typed, which may be this one's host name.
        names = {host.lower(), discovery_info.hostname.rstrip(".").lower()}
        for entry in self._async_current_entries():
            parts = urlsplit(entry.data.get(CONF_URL, ""))
            if (parts.hostname or "").lower() in {name.strip("[]") for name in names} and parts.port == discovery_info.port:
                return self.async_abort(reason="already_configured")
        await self.async_set_unique_id(url)
        self._abort_if_unique_id_configured()
        if await self._check(url, None):
            return self.async_abort(reason="cannot_connect")
        self.context["title_placeholders"] = {"name": _title(url)}
        return await self.async_step_confirm()

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start a new token prompt. The stored token was rejected, or the broker has none."""
        url = entry_data.get(CONF_URL)
        self._url = url if isinstance(url, str) else None
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Replace the caller token, or remove it and carry on read-only."""
        errors: dict[str, str] = {}
        if user_input is not None and self._url is not None:
            errors = await self._check(self._url, user_input.get(CONF_TOKEN))
            if not errors:
                data = {CONF_URL: self._url}
                if self._token:
                    data[CONF_TOKEN] = self._token
                return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Optional(CONF_TOKEN): _TOKEN}),
            description_placeholders={"url": self._url or ""},
            errors=errors,
        )

    async def _check(self, raw_url: str, raw_token: Any) -> dict[str, str]:
        try:
            url = normalize_broker_url(str(raw_url))
        except ValueError:
            return {"base": "invalid_url"}
        token = raw_token.strip() if isinstance(raw_token, str) else ""
        client = IrisClient(async_get_clientsession(self.hass), url, token or None)
        try:
            snapshot = await client.poll()
        except IrisConnectionError:
            _LOGGER.debug("broker unreachable at %s", url)
            return {"base": "cannot_connect"}
        except IrisNotIrisError:
            return {"base": "not_iris"}
        except IrisUnknownSurfaceError:
            _LOGGER.debug("unsupported read surface at %s", url)
            return {"base": "unknown_read_surface"}
        except IrisAuthError:
            return {CONF_TOKEN: "invalid_auth"}
        except IrisTokenUnsetError:
            return {CONF_TOKEN: "token_not_set"}
        self._url = url
        self._token = token or None
        self._broker_version = snapshot.broker_version or "unknown"
        return {}


def _title(url: str) -> str:
    parts = urlsplit(url)
    return parts.netloc or url
