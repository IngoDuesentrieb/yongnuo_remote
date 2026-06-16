#!/opt/homebrew/bin/python3 python3
"""
Yongnuo LED Daemon
------------------
HTTP server for controlling Yongnuo YN300 III LED lamps via Bluetooth LE.
Listens on localhost:8765 for POST requests from Home Assistant.

Lamps:
  LEFT  = YN300 III Bi-Color (5500K + 3200K) @ 5ACDEBB8-1F0E-FAD2-E59C-65E965A7BA22
  RIGHT = YN300 III 5500K only              @ 5BDB2AC5-17DE-930F-9D3E-ADF8A8BE6883

API Endpoints:
  POST /right/on
  POST /right/off
  POST /right/set   body: {"brightness": 0-100}

  POST /left/on
  POST /left/off
  POST /left/set    body: {"brightness": 0-100, "color_temp": 3200-5500}

Updated 2026 by Ingo Hoffmann <ingoehoffmann@gmail.com>
"""

import asyncio
import logging
from aiohttp import web
from bleak import BleakClient, BleakError

# ── BLE Addresses ─────────────────────────────────────────────────────────────
LEFT_ADDRESS   = "E01DD57B-DF1D-25DC-5E36-C9CF90EF567B"  # Bi-Color (links)
RIGHT_ADDRESS  = "CAE6979D-CDAE-2FF2-08E3-5570ECC0C9A1"  # 5500K only (rechts)
CHARACTERISTIC = "F000AA61-0451-4000-B000-000000000000"

# ── BLE Protocol ──────────────────────────────────────────────────────────────
PACKET_START = 0xAE
PACKET_END   = 0x56
CMD_ON       = 0xAA
CMD_OFF      = 0xEE

# Bestätigt per Test 2026-03-10:
# channel 0x01 = 3200K (warm), channel 0x02 = 5500K (kalt/cool)
CHANNEL_COOL = 0x02  # 5500K
CHANNEL_WARM = 0x01  # 3200K

# ── Config ────────────────────────────────────────────────────────────────────
PORT        = 8765
RETRY_COUNT = 3
RETRY_DELAY = 1.0

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("yongnuo")


# ── BLE Core ──────────────────────────────────────────────────────────────────

def brightness_to_ble(pct: int) -> int:
    """Map 1-100% → 0x01-0x63 (BLE brightness byte)."""
    return max(1, min(0x63, round(pct * 0x63 / 100)))


def _make_packet(channel: int, brightness_pct: int, force_on: bool = False) -> bytearray:
    """
    Build a BLE packet.
    force_on=True: immer CMD_ON auch bei brightness=0 (für Kanal-Mixing).
    force_on=False: bei brightness=0 → CMD_OFF (ganzes Gerät aus).
    """
    if brightness_pct == 0 and not force_on:
        cmd   = CMD_OFF
        value = 0x00
    else:
        cmd   = CMD_ON
        value = brightness_to_ble(brightness_pct) if brightness_pct > 0 else 0x00
    return bytearray([PACKET_START, cmd, channel, value, value, PACKET_END])


async def _send_packets(address: str, packets: list) -> None:
    """
    Eine BLE-Verbindung öffnen und mehrere Pakete nacheinander senden.
    packets = Liste von bytearray.
    """
    short = address[:8]
    for attempt in range(1, RETRY_COUNT + 1):
        try:
            async with BleakClient(address, timeout=10.0) as client:
                for pkt in packets:
                    await client.write_gatt_char(CHARACTERISTIC, pkt)
                    await asyncio.sleep(0.1)
            log.info(f"BLE OK  addr={short}… {len(packets)} Paket(e) gesendet")
            return
        except BleakError as exc:
            log.warning(f"BLE attempt {attempt}/{RETRY_COUNT} failed ({short}…): {exc}")
            if attempt < RETRY_COUNT:
                await asyncio.sleep(RETRY_DELAY)
    raise RuntimeError(f"BLE unreachable after {RETRY_COUNT} attempts: {address}")


# ── Lamp Control ──────────────────────────────────────────────────────────────

async def right_set(brightness_pct: int) -> None:
    """
    Right lamp – single channel 5500K.
    Beide Lampen hören auf LEFT_ADDRESS, Channel 0x02 = rechte Lampe.
    Protokoll: [AE, CMD, 02, val, val, 56]
    """
    if brightness_pct == 0:
        pkt = bytearray([PACKET_START, CMD_OFF, 0x02, 0x00, 0x00, PACKET_END])
    else:
        val = brightness_to_ble(brightness_pct)
        pkt = bytearray([PACKET_START, CMD_ON, 0x02, val, val, PACKET_END])
    await _send_packets(LEFT_ADDRESS, [pkt])


async def left_set(brightness_pct: int, color_temp_k: int = 5500) -> None:
    """
    Left lamp – bi-color.
    Beide Lampen hören auf LEFT_ADDRESS, Channel 0x01 = linke Lampe.
    Protokoll: [AE, CMD, 01, cool_val, warm_val, 56]
    Ein Paket steuert beide Kanäle gleichzeitig.
    color_temp_k: 3200 (vollwarm) … 5500 (vollkalt).
    """
    if brightness_pct == 0:
        pkt = bytearray([PACKET_START, CMD_OFF, 0x01, 0x00, 0x00, PACKET_END])
        await _send_packets(LEFT_ADDRESS, [pkt])
        return

    color_temp_k = max(3200, min(5500, color_temp_k))
    ratio    = (color_temp_k - 3200) / (5500 - 3200)  # 0.0=vollwarm … 1.0=vollkalt
    cool_pct = round(brightness_pct * ratio)
    warm_pct = round(brightness_pct * (1.0 - ratio))
    cool_val = brightness_to_ble(cool_pct) if cool_pct > 0 else 0x00
    warm_val = brightness_to_ble(warm_pct) if warm_pct > 0 else 0x00

    pkt = bytearray([PACKET_START, CMD_ON, 0x01, cool_val, warm_val, PACKET_END])
    await _send_packets(LEFT_ADDRESS, [pkt])


# ── HTTP Helpers ──────────────────────────────────────────────────────────────

def ok(**kwargs):
    return web.json_response({"status": "ok", **kwargs})

def err(msg: str, status: int = 500):
    return web.json_response({"status": "error", "message": msg}, status=status)


# ── HTTP Handlers – RIGHT ─────────────────────────────────────────────────────

async def right_on(req):
    try:
        await right_set(50)
        return ok(lamp="right", state="on", brightness=50)
    except Exception as e:
        return err(str(e))

async def right_off(req):
    try:
        await right_set(0)
        return ok(lamp="right", state="off")
    except Exception as e:
        return err(str(e))

async def right_set_handler(req):
    try:
        body       = await req.json()
        brightness = max(0, min(100, int(body.get("brightness", 50))))
        await right_set(brightness)
        return ok(lamp="right", brightness=brightness)
    except Exception as e:
        return err(str(e))


# ── HTTP Handlers – LEFT ──────────────────────────────────────────────────────

async def left_on(req):
    try:
        await left_set(50, 5500)  # Default: Kaltweiß 5500K, 50%
        return ok(lamp="left", state="on", brightness=50, color_temp=5500)
    except Exception as e:
        return err(str(e))

async def left_off(req):
    try:
        await left_set(0)
        return ok(lamp="left", state="off")
    except Exception as e:
        return err(str(e))

async def left_set_handler(req):
    try:
        body       = await req.json()
        brightness = max(0, min(100, int(body.get("brightness", 50))))
        color_temp = max(3200, min(5500, int(body.get("color_temp", 5500))))
        await left_set(brightness, color_temp)
        return ok(lamp="left", brightness=brightness, color_temp=color_temp)
    except Exception as e:
        return err(str(e))


# ── Healthcheck ───────────────────────────────────────────────────────────────

async def health(req):
    return web.json_response({"status": "ok", "service": "yongnuo-daemon"})


# ── App ───────────────────────────────────────────────────────────────────────

def build_app() -> web.Application:
    app = web.Application()
    app.router.add_get( "/health",    health)
    app.router.add_post("/right/on",  right_on)
    app.router.add_post("/right/off", right_off)
    app.router.add_post("/right/set", right_set_handler)
    app.router.add_post("/left/on",   left_on)
    app.router.add_post("/left/off",  left_off)
    app.router.add_post("/left/set",  left_set_handler)
    return app


if __name__ == "__main__":
    log.info(f"Yongnuo Daemon startet auf http://127.0.0.1:{PORT}")
    log.info(f"  LEFT  (Bi-Color) → {LEFT_ADDRESS}")
    log.info(f"  RIGHT (5500K)    → {RIGHT_ADDRESS}")
    web.run_app(build_app(), host="0.0.0.0", port=PORT, print=None)
