"""Home Assistant test plugins for this integration."""

from __future__ import annotations

import pytest

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations, mock_zeroconf):
    """Load custom integrations for every test, including ones that only use hass indirectly."""
    yield
