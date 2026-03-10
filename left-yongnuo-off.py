#!/usr/local/bin/python3
"""
Yongnuo Remote
-------------
Updated on 2022-06-02 by Ingo Hoffmann <ingoehoffmann@gmail.com>
"""

import sys
import asyncio

from bleak import BleakClient

LEFT_YONGNUO_ADDRESS  = "5ACDEBB8-1F0E-FAD2-E59C-65E965A7BA22"
RIGHT_YONGNUO_ADDRESS = "5BDB2AC5-17DE-930F-9D3E-ADF8A8BE6883"

LIGHT_CHARACTERISTIC  = "F000AA61-0451-4000-B000-000000000000"

PACKET_START = 0xAE
PACKET_END   = 0x56
CMD_ON       = 0xAA
CMD_OFF      = 0xEE
VAL_25       = 0x19
VAL_50       = 0x32
VAL_75       = 0x4B
VAL_99       = 0x63

async def main(channel, intensity):
    async with BleakClient(LEFT_YONGNUO_ADDRESS) as client:
        if intensity == 0: command = CMD_OFF 
        else: command = CMD_ON
        
        if intensity == 1: value = VAL_25
        elif intensity == 2: value = VAL_50
        elif intensity == 3: value = VAL_75
        else: value = VAL_99

        write_value = bytearray([PACKET_START, command, channel, value, value, PACKET_END])
        await client.write_gatt_char(LIGHT_CHARACTERISTIC, write_value)
        await asyncio.sleep(0.1)

if __name__ == "__main__":
#    asyncio.run(main(int(sys.argv[1]), int(sys.argv[2])))

    asyncio.run(main(2, 0))
