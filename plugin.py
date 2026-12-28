# ToonApiLib for Domoticz
# https://github.com/JohnvandeVrugt/toonapilib4domoticz
# by John van de Vrugt
#
# A domoticz plugin based on the toonapilib by Costas Tyfoxylos
# https://github.com/costastf/toonapilib/
"""
<plugin key="ToonApiLib" name="ToonApiLib" author="John van de Vrugt" version="1.3.1" wikilink="https://github.com/JohnvandeVrugt/toonapilib4domoticz">
    <description>
    </description>
    <params>
        <param field="Mode1" label="Legacy Access Token" password="true"/>
        <param field="Mode2" label="Authentication" required="true">
            <options>
                <option label="Legacy access token" value="legacy" default="true"/>
                <option label="Toon gateway (production, read-only)" value="production"/>
                <option label="Toon gateway (acceptance, read-only)" value="acceptance"/>
            </options>
        </param>
        <param field="Mode4" label="Gateway token file (absolute path)"/>
        <param field="Mode3" label="Update rate" required="true">
            <options>
                <option label="1 minute" value="1"/>
                <option label="2 minutes" value="2" default="true" />
                <option label="5 minutes" value="5"/>
                <option label="10 minutes" value="10"/>
                <option label="20 minutes" value="20"/>
                <option label="30 minutes" value="30"/>
                <option label="60 minutes" value="60"/>
            </options>
        </param>
        <param field="Mode6" label="Debug" width="75px">
            <options>
                <option label="True" value="Debug"/>
                <option label="False" value="Normal" default="true" />
            </options>
        </param>
    </params>
</plugin>
"""
import time
from pathlib import Path
from types import SimpleNamespace

import Domoticz
import toonapilib
from requests.exceptions import RequestException
from toonapilib.configuration import STATES

from devices.configuration import config
from devices.device_factory import DeviceFactory
from devices.gas import DeviceGas
from devices.power import DevicePower
from devices.set_point import DeviceSetPoint
from devices.temperature import DeviceTemperature
from devices.thermostat_state import DeviceThermostatState
from gateway import GatewayError, PROFILES, RateLimited, meter_readings, poll, thermostat_readings

HEARTBEATS_PER_MIN = 6


class ToonApiLibPlugin:
    _heart_beat = 0
    _heart_bead_mod = 1
    _my_toon = None
    _toon_devices = None

    def __init__(self):
        self._gateway = None
        self._gateway_devices = []
        self._gateway_power = None
        self._gateway_gas = None
        self._gateway_retry_at = 0
        self._readings = SimpleNamespace(temperature=None, thermostat=None, thermostat_state=None)

    def on_start(self):
        config.set_debug(Parameters["Mode6"] == "Debug")

        updates_per_min = 1
        if Parameters["Mode3"] != "":
            updates_per_min = int(Parameters["Mode3"])
        self._heart_bead_mod = HEARTBEATS_PER_MIN * updates_per_min

        mode = Parameters.get("Mode2") or "legacy"
        if mode in PROFILES:
            path = Path(Parameters.get("Mode4", ""))
            if not path.is_absolute():
                Domoticz.Error("Toon gateway requires an absolute token file path")
                return
            self._gateway = (path, mode)
            self._update_gateway()
            return
        if mode != "legacy":
            Domoticz.Error("Unrecognized Toon authentication mode")
            return

        Domoticz.Log("Using toonapilib version " + toonapilib.__version__ + " by " + toonapilib.__author__)
        if self._my_toon is None:
            self._create_toon_object()

        if self._my_toon is not None:
            self._toon_devices = DeviceFactory.create_devices(self._my_toon, Devices)
            self._update_devices()

    def on_command(self, Unit, Command, Level, Hue):
        if Parameters.get("Mode2") in PROFILES:
            Domoticz.Error("Toon gateway is read-only; command was not sent")
            return
        if self._toon_devices is None:
            Domoticz.Error("Toon is not connected; command was not sent")
            return
        if config.debug:
            Domoticz.Log("onCommand called for Unit " + str(Unit) + ": Parameter '" +
                         str(Command) + "', Level: " + str(Level))
        self._toon_devices.on_command(Unit, Command, Level, Hue)

    def on_heartbeat(self):
        self._heart_beat = self._heart_beat + 1
        if self._heart_beat >= self._heart_bead_mod:
            self._heart_beat = 0
            if self._gateway is not None:
                self._update_gateway()
            else:
                self._update_devices()

    def _create_toon_object(self):
        token = Parameters["Mode1"].strip()
        if not token:
            Domoticz.Error("Legacy Toon requires an existing access token")
            return
        try:
            self._my_toon = toonapilib.Toon(token)
        except (
            IndexError, RequestException, toonapilib.AgreementsRetrievalError,
            toonapilib.InvalidAuthenticationToken,
        ):
            Domoticz.Error("Legacy Toon could not load an agreement; check the access token and API availability")

    def _update_gateway(self):
        if self._gateway is None or time.monotonic() < self._gateway_retry_at:
            return
        try:
            status = poll(*self._gateway)
        except RateLimited as exc:
            self._gateway_retry_at = time.monotonic() + exc.delay
            Domoticz.Error(str(exc))
            return
        except GatewayError as exc:
            Domoticz.Error(str(exc))
            return

        for update in (self._update_thermostat, self._update_power, self._update_gas):
            try:
                update(status)
            except GatewayError as exc:
                Domoticz.Error(str(exc))

    def _update_thermostat(self, status):
        temperature, setpoint = thermostat_readings(status)
        self._readings.temperature = temperature
        self._readings.thermostat = setpoint
        active_state = status["thermostatInfo"].get("activeState")
        # Toon reports no preset while the temperature is set manually.
        try:
            preset = STATES.get(int(str(active_state)))
        except ValueError:
            preset = None
        self._readings.thermostat_state = SimpleNamespace(name=preset) if preset else None
        if not self._gateway_devices:
            self._gateway_devices = [
                DeviceTemperature(Devices, self._readings).create(),
                DeviceSetPoint(Devices, self._readings).create(),
                DeviceThermostatState(Devices, self._readings).create(),
            ]
            Domoticz.Log("Toon gateway thermostat readings received")
        for device in self._gateway_devices:
            device.update()

    def _update_power(self, status):
        readings = meter_readings(
            status, "powerUsage", "meterReadingLow", "meterReading",
            "meterReadingLowProdu", "meterReadingProdu", "value", "valueProduced",
        )
        if readings is None:
            return
        import_low, import_high, export_low, export_high, import_watts, export_watts = readings
        self._readings.power = SimpleNamespace(
            meter_reading_low=import_low, meter_reading=import_high, value=import_watts,
        )
        self._readings.solar = SimpleNamespace(
            meter_reading_low_produced=export_low, meter_reading_produced=export_high, value=export_watts,
        )
        if self._gateway_power is None:
            self._gateway_power = DevicePower(Devices, self._readings).create()
        self._gateway_power.update()

    def _update_gas(self, status):
        readings = meter_readings(status, "gasUsage", "meterReading")
        if readings is None:
            return
        self._readings.gas = SimpleNamespace(meter_reading=readings[0])
        if self._gateway_gas is None:
            self._gateway_gas = DeviceGas(Devices, self._readings, cumulative=True).create()
        self._gateway_gas.update()

    def _update_devices(self):
        if self._my_toon is not None:
            self._toon_devices.update()


global _plugin
_plugin = ToonApiLibPlugin()


def onStart():
    global _plugin
    _plugin.on_start()


def onCommand(Unit, Command, Level, Hue):
    global _plugin
    _plugin.on_command(Unit, Command, Level, Hue)


def onHeartbeat():
    global _plugin
    _plugin.on_heartbeat()
