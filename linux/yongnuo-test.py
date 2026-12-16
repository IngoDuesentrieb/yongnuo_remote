#!/usr/bin/env python3
"""
Zuordnungstest: welche MAC ist welche Lampe, welches Byte ist warm/kalt?
Aufruf:  python yongnuo-test.py FA:06:55:37:8C:2C
Beide Lampen vorher einschalten und hinschauen.
"""
import asyncio
import sys
from bleak import BleakClient

CHAR = "f000aa61-0451-4000-b000-000000000000"
STEPS = [
    ("Kanal 01, nur Byte 1 (laut Code: kalt)", [0xAE, 0xAA, 0x01, 0x32, 0x00, 0x56]),
    ("Kanal 01, nur Byte 2 (laut Code: warm)", [0xAE, 0xAA, 0x01, 0x00, 0x32, 0x56]),
    ("Kanal 02, beide Bytes",                  [0xAE, 0xAA, 0x02, 0x32, 0x32, 0x56]),
    ("AUS (Kanal 01)",                         [0xAE, 0xEE, 0x01, 0x00, 0x00, 0x56]),
    ("AUS (Kanal 02)",                         [0xAE, 0xEE, 0x02, 0x00, 0x00, 0x56]),
]


async def main(mac: str):
    print(f"Verbinde mit {mac} …")
    async with BleakClient(mac, timeout=15.0) as c:
        print("verbunden.\n")
        for i, (label, pkt) in enumerate(STEPS, 1):
            print(f"Schritt {i}: {label}  →  {bytes(pkt).hex(' ')}")
            await c.write_gatt_char(CHAR, bytearray(pkt))
            await asyncio.sleep(3)
    print("\nFertig. Welche Lampe hat bei welchem Schritt wie reagiert?")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Aufruf: python yongnuo-test.py <MAC>")
    asyncio.run(main(sys.argv[1]))
