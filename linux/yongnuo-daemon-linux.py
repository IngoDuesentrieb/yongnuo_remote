#!/usr/bin/env python3
"""
Yongnuo LED Daemon – Linux-Version
----------------------------------
Läuft in der VM „yongnuo" (Debian 13) auf dem GMKtec/Proxmox, BT-Adapter
(MediaTek MT7922) per USB durchgereicht. Home Assistant spricht ihn per HTTP an.

Unterschied zur Mac-Version: feste MAC-Adresse statt macOS-UUID,
eine gehaltene BLE-Verbindung (schneller), Zustand abfragbar.

Getestet 2026-12-16: BEIDE Lampen werden über die linke (Bi-Color) angesprochen.
  Kanal 0x01 = linke Lampe, Paket [AE, AA, 01, warm, kalt, 56]
  Kanal 0x02 = rechte Lampe (5500K), Paket [AE, AA, 02, val, val, 56]
Die rechte Lampe (D0:C4:AA:7D:DA:E5) wird nicht direkt angesprochen.

MQTT (optional, wenn MQTT_HOST gesetzt): meldet beide Lampen per Discovery
als Lichter in Home Assistant an (light.yongnuo_links / light.yongnuo_rechts).
  Befehle:  yongnuo/<lamp>/set    JSON {"state":"ON","brightness":0-100,"color_temp":3200-5500}
  Zustand:  yongnuo/<lamp>/state  (retained)
  Online:   yongnuo/status        online/offline (retained, LWT)

API:
  GET  /health
  GET  /state                     → beide Lampen
  GET  /<lamp>                    → eine Lampe (lamp = left | right)
  POST /<lamp>/on | /off | /toggle
  POST /<lamp>/set   body: {"brightness": 0-100, "color_temp": 3200-5500}
                     (color_temp nur bei der Bi-Color-Lampe links)
"""

import asyncio
import json
import logging
import os

try:
    import aiomqtt
except ImportError:          # MQTT ist optional
    aiomqtt = None

from aiohttp import web
from bleak import BleakClient
from bleak.exc import BleakError

# ── Konfiguration ─────────────────────────────────────────────────────────────
# Über diese Lampe (links, Bi-Color) laufen beide Lampen.
MASTER_MAC = os.environ.get("YONGNUO_MAC", "FA:06:55:37:8C:2C")
PORT       = int(os.environ.get("YONGNUO_PORT", "8765"))

MQTT_HOST  = os.environ.get("MQTT_HOST", "")
MQTT_PORT  = int(os.environ.get("MQTT_PORT", "1883"))
MQTT_USER  = os.environ.get("MQTT_USER") or None
MQTT_PASS  = os.environ.get("MQTT_PASS") or None
DISC_PREFIX = "homeassistant"
BASE        = "yongnuo"

CHARACTERISTIC = "f000aa61-0451-4000-b000-000000000000"
RETRY_COUNT    = 3
RETRY_DELAY    = 1.0

# ── Protokoll (aus der Mac-Version übernommen, Test 2026-03-10) ───────────────
PACKET_START = 0xAE
PACKET_END   = 0x56
CMD_ON       = 0xAA
CMD_OFF      = 0xEE
CH_LEFT      = 0x01   # Bi-Color: [AE, AA, 01, warm, kalt, 56]
CH_RIGHT     = 0x02   # 5500K:    [AE, AA, 02, val,  val,  56]

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s  %(levelname)-7s  %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("yongnuo")


def pct_to_ble(pct: int) -> int:
    """1–100 % → 0x01–0x63, 0 bleibt 0."""
    if pct <= 0:
        return 0x00
    return max(1, min(0x63, round(pct * 0x63 / 100)))


class Link:
    """Eine BLE-Verbindung zur Master-Lampe, von beiden Lampen geteilt."""

    def __init__(self, mac: str):
        self.mac = mac
        self.client: BleakClient | None = None
        self.lock = asyncio.Lock()

    def _lost(self, _client):
        log.info("BLE-Verbindung getrennt")

    async def _ensure_connected(self):
        if self.client is not None and self.client.is_connected:
            return
        self.client = BleakClient(self.mac, timeout=15.0,
                                  disconnected_callback=self._lost)
        await self.client.connect()
        log.info(f"verbunden ({self.mac})")

    async def _drop(self):
        try:
            if self.client is not None:
                await self.client.disconnect()
        except Exception:
            pass
        self.client = None

    async def send(self, pkt: bytearray, who: str):
        async with self.lock:
            for attempt in range(1, RETRY_COUNT + 1):
                try:
                    await self._ensure_connected()
                    await self.client.write_gatt_char(CHARACTERISTIC, pkt)
                    log.info(f"[{who}] gesendet {pkt.hex(' ')}")
                    return
                except (BleakError, asyncio.TimeoutError, OSError) as exc:
                    log.warning(f"[{who}] Versuch {attempt}/{RETRY_COUNT}: {exc}")
                    await self._drop()
                    if attempt < RETRY_COUNT:
                        await asyncio.sleep(RETRY_DELAY)
            raise RuntimeError(f"BLE nicht erreichbar ({self.mac})")


class Lamp:
    def __init__(self, name: str, link: Link, channel: int, bicolor: bool):
        self.name, self.link, self.channel, self.bicolor = name, link, channel, bicolor
        self.on = False
        self.brightness = 50
        self.color_temp = 5500

    # ── Logik ──
    def _packet(self, on: bool, brightness: int, color_temp: int) -> bytearray:
        if not on or brightness <= 0:
            return bytearray([PACKET_START, CMD_OFF, self.channel, 0, 0, PACKET_END])
        if self.bicolor:
            ct    = max(3200, min(5500, color_temp))
            ratio = (ct - 3200) / (5500 - 3200)        # 0 = vollwarm, 1 = vollkalt
            cool  = pct_to_ble(round(brightness * ratio))
            warm  = pct_to_ble(round(brightness * (1 - ratio)))
            return bytearray([PACKET_START, CMD_ON, self.channel, warm, cool, PACKET_END])
        val = pct_to_ble(brightness)
        return bytearray([PACKET_START, CMD_ON, self.channel, val, val, PACKET_END])

    async def apply(self, on: bool, brightness: int | None = None,
                    color_temp: int | None = None):
        b  = self.brightness if brightness is None else max(0, min(100, int(brightness)))
        ct = self.color_temp if color_temp is None else max(3200, min(5500, int(color_temp)))
        if b == 0:
            on = False
        await self.link.send(self._packet(on, b, ct), self.name)
        self.on = on
        if b > 0:
            self.brightness = b
        if self.bicolor:
            self.color_temp = ct
        await mqtt_publish_state(self)

    def state(self) -> dict:
        s = {"lamp": self.name, "on": self.on, "brightness": self.brightness}
        if self.bicolor:
            s["color_temp"] = self.color_temp
        return s


LINK = Link(MASTER_MAC)
LAMPS = {
    "left":  Lamp("left",  LINK, CH_LEFT,  bicolor=True),
    "right": Lamp("right", LINK, CH_RIGHT, bicolor=False),
}


# ── HTTP ──────────────────────────────────────────────────────────────────────
def _lamp(req) -> Lamp:
    name = req.match_info["lamp"]
    if name not in LAMPS:
        raise web.HTTPNotFound(text=f"unbekannte Lampe: {name}")
    return LAMPS[name]


def _err(e: Exception):
    log.error(str(e))
    return web.json_response({"status": "error", "message": str(e)}, status=503)


async def h_health(_req):
    return web.json_response({"status": "ok", "service": "yongnuo-daemon-linux"})


async def h_state(_req):
    return web.json_response({k: l.state() for k, l in LAMPS.items()})


async def h_lamp_state(req):
    return web.json_response(_lamp(req).state())


async def h_on(req):
    lamp = _lamp(req)
    try:
        await lamp.apply(True)
        return web.json_response(lamp.state())
    except Exception as e:
        return _err(e)


async def h_off(req):
    lamp = _lamp(req)
    try:
        await lamp.apply(False)
        return web.json_response(lamp.state())
    except Exception as e:
        return _err(e)


async def h_toggle(req):
    lamp = _lamp(req)
    try:
        await lamp.apply(not lamp.on)
        return web.json_response(lamp.state())
    except Exception as e:
        return _err(e)


async def h_set(req):
    lamp = _lamp(req)
    try:
        body = await req.json() if req.can_read_body else {}
        b  = body.get("brightness")
        ct = body.get("color_temp")
        await lamp.apply(True if b is None or int(b) > 0 else False, b, ct)
        return web.json_response(lamp.state())
    except Exception as e:
        return _err(e)


def build_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/health", h_health)
    app.router.add_get("/state", h_state)
    app.router.add_get("/{lamp}", h_lamp_state)
    app.router.add_post("/{lamp}/on", h_on)
    app.router.add_post("/{lamp}/off", h_off)
    app.router.add_post("/{lamp}/toggle", h_toggle)
    app.router.add_post("/{lamp}/set", h_set)
    return app


# ── MQTT / Home-Assistant-Discovery ───────────────────────────────────────────
MQTT_CLIENT = None
NICE = {"left": "Yongnuo links", "right": "Yongnuo rechts"}


def ha_state(lamp: Lamp) -> dict:
    s = {"state": "ON" if lamp.on else "OFF", "brightness": lamp.brightness}
    if lamp.bicolor:
        s["color_mode"] = "color_temp"
        s["color_temp"] = lamp.color_temp
    else:
        s["color_mode"] = "brightness"
    return s


def discovery(lamp: Lamp) -> dict:
    cfg = {
        "name": None,                       # Entität heißt wie das Gerät
        "unique_id": f"yongnuo_{lamp.name}",
        "schema": "json",
        "command_topic": f"{BASE}/{lamp.name}/set",
        "state_topic": f"{BASE}/{lamp.name}/state",
        "availability_topic": f"{BASE}/status",
        "brightness": True,
        "brightness_scale": 100,
        "device": {
            "identifiers": [f"yongnuo_{lamp.name}"],
            "name": NICE[lamp.name],
            "manufacturer": "Yongnuo",
            "model": "YN300 III Bi-Color" if lamp.bicolor else "YN300 III 5500K",
            "suggested_area": "Lab",
        },
    }
    if lamp.bicolor:
        cfg.update({"supported_color_modes": ["color_temp"],
                    "color_temp_kelvin": True,
                    "min_kelvin": 3200, "max_kelvin": 5500})
    else:
        cfg["supported_color_modes"] = ["brightness"]
    return cfg


async def mqtt_publish_state(lamp: Lamp):
    if MQTT_CLIENT is None:
        return
    try:
        await MQTT_CLIENT.publish(f"{BASE}/{lamp.name}/state",
                                  json.dumps(ha_state(lamp)), retain=True)
    except Exception as e:
        log.warning(f"MQTT-Status nicht gesendet: {e}")


async def mqtt_announce(client):
    for lamp in LAMPS.values():
        await client.publish(f"{DISC_PREFIX}/light/yongnuo_{lamp.name}/config",
                             json.dumps(discovery(lamp)), retain=True)
    await client.publish(f"{BASE}/status", "online", retain=True)
    for lamp in LAMPS.values():
        await client.publish(f"{BASE}/{lamp.name}/state",
                             json.dumps(ha_state(lamp)), retain=True)


async def mqtt_command(lamp: Lamp, payload: str):
    try:
        cmd = json.loads(payload)
    except json.JSONDecodeError:
        cmd = {"state": payload.strip().upper()}
    on = str(cmd.get("state", "ON")).upper() == "ON"
    try:
        await lamp.apply(on, cmd.get("brightness"), cmd.get("color_temp"))
    except Exception as e:
        log.error(f"[{lamp.name}] MQTT-Befehl fehlgeschlagen: {e}")
        await mqtt_publish_state(lamp)      # HA auf echten Zustand zurücksetzen


async def mqtt_loop():
    global MQTT_CLIENT
    if not MQTT_HOST:
        log.info("MQTT aus (MQTT_HOST nicht gesetzt)")
        return
    if aiomqtt is None:
        log.error("MQTT_HOST gesetzt, aber aiomqtt fehlt (pip install aiomqtt)")
        return
    will = aiomqtt.Will(f"{BASE}/status", "offline", retain=True)
    while True:
        try:
            async with aiomqtt.Client(MQTT_HOST, MQTT_PORT, username=MQTT_USER,
                                      password=MQTT_PASS, identifier="yongnuo-daemon",
                                      will=will) as client:
                MQTT_CLIENT = client
                log.info(f"MQTT verbunden ({MQTT_HOST}:{MQTT_PORT})")
                await client.subscribe(f"{BASE}/+/set")
                await client.subscribe(f"{DISC_PREFIX}/status")
                await mqtt_announce(client)
                async for msg in client.messages:
                    topic = str(msg.topic)
                    payload = msg.payload.decode(errors="replace")
                    if topic == f"{DISC_PREFIX}/status":
                        if payload == "online":          # HA neu gestartet
                            await mqtt_announce(client)
                        continue
                    name = topic.split("/")[1]
                    if name in LAMPS:
                        asyncio.create_task(mqtt_command(LAMPS[name], payload))
        except aiomqtt.MqttError as e:
            MQTT_CLIENT = None
            log.warning(f"MQTT getrennt: {e} – neuer Versuch in 5 s")
            await asyncio.sleep(5)


async def main():
    log.info(f"Yongnuo-Daemon (Linux) auf Port {PORT}")
    log.info(f"  beide Lampen über {MASTER_MAC} (links=Kanal 01, rechts=Kanal 02)")
    runner = web.AppRunner(build_app())
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    await mqtt_loop()
    await asyncio.Event().wait()     # ohne MQTT: nur HTTP weiterlaufen lassen


if __name__ == "__main__":
    asyncio.run(main())
