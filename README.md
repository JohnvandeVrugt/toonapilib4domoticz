# toonapilib4domoticz
A simple toonapilib based python plugin for domoticz
<br>
<br>
Disclaimer: work in progress<br>
Disclaimer2: not a python expert
<br>
<br>
Todo - add support for
* lights
* smoke detectors
<br>
Refactoring / documentation
<br>
<br>
This plugin will not work with Domoticz Stable Release 4.9700 but from Stable Release 4.10717 on it will work.
Best is to use the development (beta) version of domoticz to make sure everything keeps working fine.

If Toon does not provide a setpoint for a preset, an updated `toonapilib`
reports it as unavailable. The plugin logs the error and keeps the previous
scene displayed instead of changing it.
