"""SolarAssistant — Home Assistant integration entry points."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import CONF_ENABLED_TOPICS, DOMAIN, SYSTEM_PREFIX
from .coordinator import SolarAssistantCoordinator

PLATFORMS = ["binary_sensor", "number", "select", "sensor", "switch"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator = SolarAssistantCoordinator(hass, entry)
    await coordinator.async_start()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        hass.config_entries.async_update_entry(
            entry, options=_with_system_metrics_enabled(entry.options), minor_version=2
        )
    return True


def _with_system_metrics_enabled(options: Mapping[str, Any]) -> dict[str, Any]:
    """Saved selections predate selectable system metrics, so add `system/*` to keep them on."""
    options = dict(options)
    topics = options.get(CONF_ENABLED_TOPICS)
    if topics is not None:
        options[CONF_ENABLED_TOPICS] = sorted({*topics, f"{SYSTEM_PREFIX}*"})
    return options


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        coordinator: SolarAssistantCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_stop()
    return unloaded


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop sensors that fall outside the new enabled-topic selection, then reload the entry.

    Only read-only sensor entities are governed by the topic selection. The
    settings platforms (number/select/switch) and the connection binary_sensor
    are always created by their own platforms, so they are left untouched.
    """
    if entry.options.get(CONF_ENABLED_TOPICS) is not None:
        registry = er.async_get(hass)
        # Defensive: the listener is removed on unload, but keep this from
        # raising if an entry update races an unload (e.g. reconfigure).
        coordinator: SolarAssistantCoordinator | None = hass.data.get(DOMAIN, {}).get(
            entry.entry_id
        )
        if coordinator is None:
            return
        prefix = f"{entry.unique_id}_"
        for ent in list(er.async_entries_for_config_entry(registry, entry.entry_id)):
            if ent.domain != "sensor" or not ent.unique_id.startswith(prefix):
                continue
            topic = ent.unique_id[len(prefix):]
            if not coordinator.should_create_sensor(topic):
                registry.async_remove(ent.entity_id)
    await hass.config_entries.async_reload(entry.entry_id)
