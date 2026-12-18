# Kalico on the K2 Pro main and nozzle MCUs (experimental)

`main.config` and `nozzle.config` build Kalico for the two GD32F303 boards that
run Creality's Klipper fork today. `scripts/k2_mcu_firmware.py` builds them and
packs each build the way Creality's loader and the T113's stock updater accept:

| Offset | Content |
| --- | --- |
| `0x0000` | stock application (`mcu0_120_G32-mcu0_001_000`, `noz0_130_G30-noz0_021_000`) |
| `0x00dc` | trampoline in unused vector slots: VTOR = `0x0800B000`, Kalico's stack, jump to its reset vector |
| `0x0200` | Creality header: version `kal0_xxx_yyy`, CRC-16 (nozzle poly `0x8005`, main poly `0x1021`), length |
| one `bl` | in the stock start-up, after its clock and NVIC set-up, turned into `b.w` to the trampoline |
| `0x8000` | Kalico, linked at `0x0800B000` |

The layout is the one of Jacob10383's `native-mcu-beta` images: repacking his
two files with the script gives the same bytes outside the header. Only stock
files listed by SHA-256 in `STOCK_BASES` are accepted. The Creality loader
(`0x08000000`-`0x08002fff`) is never written, so the stock files can always be
flashed back.

The configs keep 230400 baud (the T113 bridge opens the UARTs at that rate) and
the stock `INITIAL_PINS` of the K2 Pro boards. The K2 Plus main board
(`mcu0_140`) has different ones.

```
python3 scripts/k2_mcu_firmware.py --stock-dir <copy of /usr/share/klipper/fw/F012>
```

The installer helper does the whole round trip: `./helper.sh t113 mcu-kalico
build | flash | restore`. Klipper needs the native host configuration
(`load_cell_probe` instead of `prtouch`) to talk to this firmware.
