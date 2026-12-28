import sys
import unittest
from unittest.mock import Mock, PropertyMock, patch

from toonapilib import InvalidThermostatState


class ThermostatSceneTests(unittest.TestCase):
    def test_unavailable_preset_does_not_change_displayed_scene(self):
        domoticz = Mock()
        with patch.dict(sys.modules, {"Domoticz": domoticz}):
            from devices.thermostat_state import DeviceThermostatState

        toon = Mock()
        device = DeviceThermostatState({}, toon)
        display = Mock()
        device.plugin_devices[device.unit] = display
        with patch.object(type(toon), "thermostat_state", create=True, new_callable=PropertyMock,
                          side_effect=InvalidThermostatState("Sleep unavailable")):
            device.on_command(device.unit, "Set Level", 20, "")

        display.Update.assert_not_called()
        domoticz.Error.assert_called_once_with("Could not set " + device.name + ": Sleep unavailable")
