# Yongnuo Daemon – Setup

## Abhängigkeiten installieren

```bash
pip3 install bleak aiohttp
```

## ⚠️ Channel-Mapping bestätigen (einmalig!)

Bevor der Daemon produktiv läuft: In `yongnuo-daemon.py` sind die Konstanten:
```python
CHANNEL_COOL = 0x01  # vermutlich 5500K
CHANNEL_WARM = 0x02  # vermutlich 3200K
```
Zum Testen einfach beide Scripts ausführen und schauen welcher Kanal leuchtet:
**Schritt 1: Aktuelle BLE-UUIDs ermitteln** (macOS vergibt neue UUIDs nach Neustart!)

```bash
python3 -c "
import asyncio
from bleak import BleakScanner

async def scan():
    print('Scanne 10 Sekunden... (Lampen einschalten!)')
    devices = await BleakScanner.discover(timeout=10.0)
    for d in devices:
        name = d.name or '(kein Name)'
        if 'YONGNUO' in name.upper() or 'LED' in name.upper():
            print('*** GEFUNDEN: ' + repr(name) + ' -> ' + d.address)
        else:
            print('    ' + repr(name) + ' -> ' + d.address)

asyncio.run(scan())"
```

Die gefundenen UUIDs in `yongnuo-daemon.py` bei `LEFT_ADDRESS` und `RIGHT_ADDRESS` eintragen!

**Schritt 2: Channel-Mapping testen** (welcher Kanal ist warm, welcher kalt?)

```bash
python3 -c "
import asyncio
from bleak import BleakClient

ADRESSE = 'HIER-NEUE-UUID-EINTRAGEN'

async def t():
    async with BleakClient(ADRESSE) as c:
        await c.write_gatt_char('F000AA61-0451-4000-B000-000000000000', bytearray([0xAE,0xAA,0x01,0x32,0x32,0x56]))
        await asyncio.sleep(0.5)

asyncio.run(t())"
```
Leuchtet sie warm oder kalt? Falls falsch herum: `CHANNEL_COOL` und `CHANNEL_WARM` in `yongnuo-daemon.py` tauschen.

## Daemon manuell testen

```bash
python3 yongnuo-daemon.py
```

Dann in einem anderen Terminal:
```bash
# Healthcheck
curl http://localhost:8765/health

# Rechte Lampe an
curl -X POST http://localhost:8765/right/on

# Linke Lampe: 75%, Warmweiß 3200K
curl -X POST http://localhost:8765/left/set \
     -H "Content-Type: application/json" \
     -d '{"brightness": 75, "color_temp": 3200}'

# Alle aus
curl -X POST http://localhost:8765/left/off
curl -X POST http://localhost:8765/right/off
```

## launchd: Autostart einrichten

```bash
# Plist in LaunchAgents kopieren
cp com.ingo.yongnuo.plist ~/Library/LaunchAgents/

# Laden & starten
launchctl load ~/Library/LaunchAgents/com.ingo.yongnuo.plist
launchctl start com.ingo.yongnuo
```

Logs checken:
```bash
tail -f /tmp/yongnuo-daemon.log
tail -f /tmp/yongnuo-daemon.error.log
```

Daemon stoppen / neu starten:
```bash
launchctl stop com.ingo.yongnuo
launchctl start com.ingo.yongnuo
```

Autostart deaktivieren:
```bash
launchctl unload ~/Library/LaunchAgents/com.ingo.yongnuo.plist
```

## Home Assistant – REST Commands

In `configuration.yaml`:
```yaml
rest_command:
  yongnuo_left_on:
    url: "http://127.0.0.1:8765/left/on"
    method: POST

  yongnuo_left_off:
    url: "http://127.0.0.1:8765/left/off"
    method: POST

  yongnuo_left_set:
    url: "http://127.0.0.1:8765/left/set"
    method: POST
    content_type: "application/json"
    payload: '{"brightness": {{ brightness }}, "color_temp": {{ color_temp }}}'

  yongnuo_right_on:
    url: "http://127.0.0.1:8765/right/on"
    method: POST

  yongnuo_right_off:
    url: "http://127.0.0.1:8765/right/off"
    method: POST
```

## Hinweise

- Der Daemon lauscht nur auf `127.0.0.1` (localhost) – nicht von außen erreichbar
- BLE-Verbindung wird pro Kommando frisch aufgebaut (kein Persistent Connection)
- Bei BLE-Fehler: 3 Versuche mit 1s Pause
- Python-Pfad in der Plist: `/opt/homebrew/bin/python3` (M1 Homebrew)
  Falls nötig anpassen: `which python3` im Terminal
