"""A small fake Home Assistant: area/device/entity registries and states (neutral names).

Shaped like the websocket answers to ``config/area_registry/list``,
``config/device_registry/list``, ``config/entity_registry/list`` and ``get_states``.
"""
from __future__ import annotations

from typing import Any


def _st(eid: str, name: str, state: str = "on", **attrs: Any) -> dict[str, Any]:
    return {"entity_id": eid, "state": state, "attributes": {"friendly_name": name, **attrs}}


def registry() -> dict[str, list[dict[str, Any]]]:
    areas = [{"area_id": "kitchen", "name": "Kitchen"},
             {"area_id": "living_room", "name": "Living Room"},
             {"area_id": "garage", "name": "Garage"}]
    devices = [{"id": "dev_kitchen_sensor", "area_id": "kitchen"},
               {"id": "dev_living_thermo", "area_id": "living_room"},
               {"id": "dev_garage_cam", "area_id": "garage"}]
    entities = [
        # Kitchen: entities by area, and one through its device
        {"entity_id": "light.kitchen", "area_id": "kitchen"},
        {"entity_id": "light.kitchen_counter", "area_id": "kitchen"},
        {"entity_id": "sensor.kitchen_temperature", "device_id": "dev_kitchen_sensor"},
        {"entity_id": "sensor.kitchen_humidity", "device_id": "dev_kitchen_sensor"},
        {"entity_id": "sensor.kitchen_battery", "device_id": "dev_kitchen_sensor",
         "entity_category": "diagnostic"},
        {"entity_id": "switch.kitchen_fan", "area_id": "kitchen"},
        {"entity_id": "switch.kitchen_hidden", "area_id": "kitchen", "hidden_by": "user"},
        {"entity_id": "light.kitchen_old", "area_id": "kitchen", "disabled_by": "user"},
        {"entity_id": "scene.kitchen_dinner", "area_id": "kitchen"},
        {"entity_id": "script.kitchen_coffee", "area_id": "kitchen"},
        # Living room
        {"entity_id": "climate.living_room", "device_id": "dev_living_thermo"},
        {"entity_id": "light.living_room_floor_lamp", "area_id": "living_room"},
        {"entity_id": "cover.living_room_blinds", "area_id": "living_room"},
        {"entity_id": "sensor.living_room_power", "area_id": "living_room"},
        # Garage
        {"entity_id": "camera.garage", "device_id": "dev_garage_cam"},
        # No area
        {"entity_id": "weather.home"},
    ]
    states = [
        _st("light.kitchen", "Kitchen Light"),
        _st("light.kitchen_counter", "Kitchen Counter Light", "off"),
        _st("sensor.kitchen_temperature", "Kitchen Temperature", "21.5",
            device_class="temperature", unit_of_measurement="°C"),
        _st("sensor.kitchen_humidity", "Kitchen Humidity", "48",
            device_class="humidity", unit_of_measurement="%"),
        _st("sensor.kitchen_battery", "Kitchen Sensor Battery", "90",
            device_class="battery", unit_of_measurement="%"),
        _st("switch.kitchen_fan", "Kitchen Fan", "off"),
        _st("scene.kitchen_dinner", "Kitchen Dinner", "2026-11-30T18:00:00"),
        _st("script.kitchen_coffee", "Make Coffee", "off"),
        _st("climate.living_room", "Living Room", "heat", current_temperature=20.5),
        _st("light.living_room_floor_lamp", "Living Room Floor Lamp", "off"),
        _st("cover.living_room_blinds", "Living Room Blinds", "open"),
        _st("sensor.living_room_power", "Living Room TV Power", "84",
            device_class="power", unit_of_measurement="W"),
        _st("camera.garage", "Garage Camera", "idle"),
        _st("weather.home", "Home", "sunny", temperature=12),
        _st("sun.sun", "Sun", "above_horizon"),  # not in the registry (a built-in)
    ]
    return {"areas": areas, "devices": devices, "entities": entities, "states": states}
