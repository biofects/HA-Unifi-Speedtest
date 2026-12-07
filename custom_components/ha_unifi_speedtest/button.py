import logging
import asyncio

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.components.button import ButtonEntity

from .const import DOMAIN, INTEGRATION_NAME, CONF_ENABLE_MULTI_WAN, DEFAULT_ENABLE_MULTI_WAN
from .api import SpeedTestStartUnavailable, UniFiOSAPI

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    """Set up UniFi Speed Test button entities."""
    api: UniFiOSAPI = hass.data[DOMAIN][entry.entry_id]

    entities: list[ButtonEntity] = []

    # Always add the "all WANs" button
    entities.append(StartSpeedTestAllButton(api, entry))

    # Check if multi-WAN is enabled
    enable_multi_wan = entry.options.get(CONF_ENABLE_MULTI_WAN, 
                                         entry.data.get(CONF_ENABLE_MULTI_WAN, DEFAULT_ENABLE_MULTI_WAN))

    # If we have recent data and multi-WAN is enabled, create per-WAN buttons
    coordinator = hass.data[DOMAIN].get(f"{entry.entry_id}_coordinator")
    created_keys: set[str] = set()

    if enable_multi_wan and coordinator and coordinator.data and isinstance(coordinator.data, dict):
        wan_status_map = hass.data[DOMAIN].get(f"{entry.entry_id}_wan_status", {})

        for wan in coordinator.data.get('wan_interfaces', []):
            iface = wan.get('interface_name') or wan.get('interface')
            group = str(wan.get('wan_networkgroup') or 'WAN')
            if iface and not wan_status_map.get(iface, {}).get("link_down"):
                key = f"{iface}_{group}"
                if key not in created_keys:
                    created_keys.add(key)
                    entities.append(StartSpeedTestWanButton(api, entry, iface, group))
                    _LOGGER.info(f"Created button for WAN: {group} ({iface})")

    async_add_entities(entities, True)
    _LOGGER.info(f"Added {len(entities)} button entities")

    # Dynamically add per-WAN buttons as new WANs are discovered by sensors
    if enable_multi_wan and coordinator:
        def _coordinator_listener():
            """Listen for new WANs discovered by coordinator."""
            data = coordinator.data
            if not data or not isinstance(data, dict):
                return
            new_entities: list[ButtonEntity] = []
            
            # Get WAN status from cached data instead of making blocking API call
            wan_status_map = hass.data.get(DOMAIN, {}).get(f"{entry.entry_id}_wan_status", {})
            
            for wan in data.get('wan_interfaces', []):
                iface = wan.get('interface_name') or wan.get('interface')
                group = str(wan.get('wan_networkgroup') or 'WAN')
                if not iface or wan_status_map.get(iface, {}).get("link_down"):
                    continue
                key = f"{iface}_{group}"
                if key not in created_keys:
                    _LOGGER.info(f"Discovered new WAN for button entity: {group} ({iface})")
                    created_keys.add(key)
                    new_entities.append(StartSpeedTestWanButton(api, entry, iface, group))
            if new_entities:
                async_add_entities(new_entities, True)
        
        entry.async_on_unload(
            coordinator.async_add_listener(_coordinator_listener)
        )


class StartSpeedTestAllButton(ButtonEntity):
    """Button to start speed test on all WAN interfaces."""
    
    def __init__(self, api: UniFiOSAPI, entry: ConfigEntry):
        """Initialize the button."""
        self._api = api
        self._entry = entry
        self._attr_name = f"{INTEGRATION_NAME} Run Speedtest (All WANs)"
        self._attr_unique_id = f"{DOMAIN}_button_speedtest_all_{entry.entry_id}"
        self._attr_icon = "mdi:speedometer"

    async def async_press(self) -> None:
        """Handle the button press."""
        _LOGGER.info("Button pressed: Start speedtest for all WANs")
        try:
            await self.hass.async_add_executor_job(self._api.start_speed_test)
            _LOGGER.info("Speed test started successfully")
            
            # Trigger coordinator refreshes to show results quickly
            coordinator = self.hass.data[DOMAIN].get(f"{self._entry.entry_id}_coordinator")
            if coordinator:
                async def _post_refreshes():
                    """Refresh coordinator at intervals after test starts."""
                    for t in (10, 30, 60, 120):
                        await asyncio.sleep(t)
                        _LOGGER.debug(f"Button-triggered refresh after {t}s")
                        await coordinator.async_request_refresh()
                self._entry.async_create_background_task(
                    self.hass,
                    _post_refreshes(),
                    f"{DOMAIN} button speedtest refreshes",
                )
                
        except SpeedTestStartUnavailable as err:
            raise HomeAssistantError(str(err)) from err
        except Exception as e:
            _LOGGER.error(f"Failed to start speed test: {e}")
            raise


class StartSpeedTestWanButton(ButtonEntity):
    """Button to start speed test on a specific WAN interface."""
    
    def __init__(self, api: UniFiOSAPI, entry: ConfigEntry, interface_name: str, wan_group: str):
        """Initialize the button."""
        self._api = api
        self._entry = entry
        self._iface = interface_name
        self._group = wan_group
        self._attr_name = f"{INTEGRATION_NAME} Run Speedtest ({wan_group} - {interface_name})"
        self._attr_unique_id = f"{DOMAIN}_button_speedtest_{entry.entry_id}_{interface_name}_{wan_group}"
        self._attr_icon = "mdi:speedometer"

    async def async_press(self) -> None:
        """Handle the button press."""
        _LOGGER.info(f"Button pressed: Start speedtest for {self._group} ({self._iface})")
        try:
            await self.hass.async_add_executor_job(self._api.start_speed_test, self._iface)
            _LOGGER.info(f"Speed test started successfully for {self._iface}")
            
            # Trigger coordinator refreshes to show results quickly
            coordinator = self.hass.data[DOMAIN].get(f"{self._entry.entry_id}_coordinator")
            if coordinator:
                async def _post_refreshes():
                    """Refresh coordinator at intervals after test starts."""
                    for t in (10, 30, 60, 120):
                        await asyncio.sleep(t)
                        _LOGGER.debug(f"Button-triggered refresh after {t}s for {self._iface}")
                        await coordinator.async_request_refresh()
                self._entry.async_create_background_task(
                    self.hass,
                    _post_refreshes(),
                    f"{DOMAIN} button speedtest refreshes {self._iface}",
                )
                
        except SpeedTestStartUnavailable as err:
            raise HomeAssistantError(str(err)) from err
        except Exception as e:
            _LOGGER.error(f"Failed to start speed test for {self._iface}: {e}")
            raise
