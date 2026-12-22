"""Entité climate d'une zone : deux consignes (chauffe / froid), mode et préréglages."""
from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE, ATTR_TARGET_TEMP_HIGH, ATTR_TARGET_TEMP_LOW, PRESET_NONE,
    ClimateEntity, ClimateEntityFeature, HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from .const import (
    ALLOWED_ALL, CONF_ASSOCIATED_CLIMATE, CONF_FRACTION_ENTITY, CONF_OUTDOOR_ENTITY,
    CONF_TEMP_ENTITY, CONF_VALVES, MAX_TEMP, MIN_TEMP,
)
from .entity import ControllerEntity
from .helpers import read_number


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([ZoneClimate(entry.runtime_data)])


class ZoneClimate(ControllerEntity, ClimateEntity):
    """Thermostat de zone : ne pilote rien, publie un pourcentage."""

    _attr_name = None
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP  # une consigne de froid à 35 °C = clim coupée

    def __init__(self, controller) -> None:
        super().__init__(controller, "zone")
        self._attr_translation_key = None
        self._attr_hvac_modes = [HVACMode(m) for m in controller.hvac_modes]
        self._attr_preset_modes = [PRESET_NONE, *controller.preset_names.values()]
        features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.PRESET_MODE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        if controller.allowed == ALLOWED_ALL:
            features |= ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        if controller.cfg.get(CONF_ASSOCIATED_CLIMATE):
            features |= ClimateEntityFeature.FAN_MODE
        self._attr_supported_features = features

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        watched = [self._ctrl.cfg[CONF_TEMP_ENTITY]]
        if outdoor := self._ctrl.cfg.get(CONF_OUTDOOR_ENTITY):
            watched.append(outdoor)
        if fraction := self._ctrl.cfg.get(CONF_FRACTION_ENTITY):
            watched.append(fraction)
        if associated := self._ctrl.cfg.get(CONF_ASSOCIATED_CLIMATE):
            watched.append(associated)

        @callback
        def _on_source_event(_event: Event) -> None:
            self.async_write_ha_state()

        self.async_on_remove(
            async_track_state_change_event(self.hass, watched, _on_source_event)
        )

    @property
    def current_temperature(self) -> float | None:
        return self._ctrl.current_temperature

    @property
    def target_temperature(self) -> float | None:
        mode = self._ctrl.hvac_mode
        if mode == "heat_cool":
            return None  # en mode auto, l'interface affiche la plage basse / haute
        return self._ctrl.target_cool if mode == "cool" else self._ctrl.target_heat

    @property
    def target_temperature_low(self) -> float:
        return self._ctrl.target_heat

    @property
    def target_temperature_high(self) -> float:
        return self._ctrl.target_cool

    @property
    def hvac_mode(self) -> HVACMode:
        return HVACMode(self._ctrl.hvac_mode)

    @property
    def preset_mode(self) -> str:
        slug = self._ctrl.preset
        return self._ctrl.preset_names.get(slug, PRESET_NONE) if slug else PRESET_NONE

    @property
    def fan_mode(self) -> str | None:
        entity = self._ctrl.cfg.get(CONF_ASSOCIATED_CLIMATE)
        if not entity:
            return None
        state = self.hass.states.get(entity)
        if state is None:
            return None
        return state.attributes.get("fan_mode")

    @property
    def fan_modes(self) -> list[str] | None:
        entity = self._ctrl.cfg.get(CONF_ASSOCIATED_CLIMATE)
        if not entity:
            return None
        state = self.hass.states.get(entity)
        if state is None:
            return None
        return state.attributes.get("fan_modes")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {}
        if (smoothed := getattr(self._ctrl, "temp_smoothed", None)) is not None:
            attrs["Température lissée"] = smoothed
        if outdoor_entity := self._ctrl.cfg.get(CONF_OUTDOOR_ENTITY):
            attrs["Température extérieure"] = read_number(
                self._ctrl.hass, outdoor_entity, temperature=True
            )
        if self._ctrl.has_heat:
            attrs["Puissance chaudière"] = self._ctrl.power_boiler
            if hasattr(self._ctrl, "power_ac"):
                attrs["Puissance clim"] = self._ctrl.power_ac
            elif self._ctrl.cfg.get(CONF_FRACTION_ENTITY):
                attrs["Puissance de chauffe"] = self._ctrl.power_heat
        if self._ctrl.has_cool:
            attrs["Puissance de froid"] = self._ctrl.power_cool
        if self._ctrl.cfg.get(CONF_VALVES):
            attrs["Ouverture des vannes"] = self._ctrl.valve_target
        if self._ctrl.cfg.get(CONF_FRACTION_ENTITY):
            attrs["Fraction chaudière"] = self._ctrl.fraction
        return attrs

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Transmet le mode de ventilation à la clim associée."""
        entity = self._ctrl.cfg.get(CONF_ASSOCIATED_CLIMATE)
        if not entity:
            return
        await self.hass.services.async_call(
            "climate", "set_fan_mode", {"entity_id": entity, "fan_mode": fan_mode}, blocking=False
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._ctrl.async_set_hvac_mode(hvac_mode.value)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            await self._ctrl.async_set_hvac_mode(HVACMode(mode).value)
        low = kwargs.get(ATTR_TARGET_TEMP_LOW)
        high = kwargs.get(ATTR_TARGET_TEMP_HIGH)
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is not None:  # consigne unique : celle du sens du mode courant
            if self._ctrl.hvac_mode == "cool":
                high = temp
            else:
                low = temp
        if low is not None or high is not None:
            await self._ctrl.async_set_targets(
                None if low is None else float(low), None if high is None else float(high)
            )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self._ctrl.async_set_preset(preset_mode)
