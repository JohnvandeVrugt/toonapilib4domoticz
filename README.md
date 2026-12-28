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
## Toon gateway OAuth (Linux)

The existing **Legacy access token** mode still accepts a pre-issued production
token. For a registered Toon gateway application, use **Toon gateway** instead.
This mode provides read-only room temperature, setpoint, thermostat scene and
P1 electricity and gas meters where Toon supplies those readings. Electricity
uses cumulative import and export counters in Wh and live power in W. Gas uses
the cumulative meter reading in liters, not the daily usage. It does not send
thermostat commands.

Register `http://127.0.0.1:18081/oauth/callback` for a production Toon app and
use its consumer key and secret. On the host, create a mode-0700 directory
accessible to the plugin, then run:

```sh
python3 authorize_toon.py production /path/to/private/production.json
```

Follow the browser link on the same machine, sign in with your production
account, and select the intended agreement if prompted.
If the browser cannot reach the loopback listener after sign-in, retry with
`--paste-callback` and paste the address-bar URL only into the hidden terminal
prompt. The registered callback URI does not change.
Set the plugin's **Authentication** to **Toon gateway (production, read-only)**
and its **Gateway token file** to the absolute path to `production.json` as
seen by Domoticz. It must be able
to write to the directory to persist refreshes. If Domoticz runs in a container,
mount the private directory, not the individual file. Disable the hardware
while reauthorizing. Never share the token file, which includes the app secret.

For acceptance testing, use an acceptance-entitled app and acceptance account,
run `python3 authorize_toon.py acceptance /path/to/private/acceptance.json`, and
select **Toon gateway (acceptance, read-only)** with the `acceptance.json` file.
