# K2 Pro / K2-OpenHost integration status

This branch is the current integrated Kalico target for the K2-OpenHost project.

## Upstream attribution

The code base is inherited from `Jacob10383/kalico`, itself based on `KalicoCrew/kalico` and ultimately `Klipper3d/klipper`. K2-specific extra implementations are inherited from Jacob/Jacobean's public K2 custom-firmware work. Those upstream authorship references remain intact.

## Integrated components

- K2 Pro baseline configuration;
- Jacobean K2 extras used by the real K2 hardware;
- K2 Pro CFS four-byte `BOX_STATE` compatibility;
- protected CFS `observation_mode` with a CFS-layer guard;
- Jacob-compatible CFS print metadata/mapping API for Mainsail;
- K2 Pro closed-loop motor-control topology and tuned configuration;
- startup delay/retry handling for external-host boot timing;
- Jacob10383's 071c813 update: native logical-tool mapping and the `_BOX_PAUSE_CAPTURE` / `_BOX_RESUME_PREPARE` / `_BOX_RESUME_COMMIT` pause contract;
- CFS mapping warnings, strict material-variant rule and manual runout order;
- OrcaSlicer filament Sync through Moonraker `lane_data`;
- tracked G-code shell command support (Cartographer comes from the official plugin and is not tracked here);
- CI: Ruff, firmware build and the strict MkDocs build.

## Current transport

```text
Main MCU     -> /dev/k2-main   -> T113 ttyGS0 -> ttyS2
Nozzle MCU   -> /dev/k2-nozzle -> T113 ttyGS1 -> ttyS3
RS-485/CFS   -> /dev/k2-rs485  -> T113 ttyGS2 -> ttyS5
Cartographer -> direct USB on the CM5
```

The installer helper's udev rule creates the `/dev/k2-*` names (vendor `0525:a4a6`, interfaces 00/01/02), the same with the T113 on slot A or slot B. `config/k2/printer.cfg` and the start gate use them. Never use `/dev/ttyUSB0/1/2`.
The Klipper start gate (`scripts/install-k2-openhost-systemd-gate.sh`) waits for the transport devices before Klipper starts.

- When the gadget reconnects (USB glitch, T113 bridge restart with a rebind) while Klipper still holds the old ports, the new ports come up as `ttyUSB2/3/4`.
- With `ttyUSBn` names, `FIRMWARE_RESTART` then fails until Klipper is stopped and the gadget re-enumerated. With the udev or `by-id` names, it reconnects.
- Measured in the [USB bridge tests](https://github.com/MzTechnology97/K2-OpenHost/blob/main/docs/en/USB_BRIDGE.md).

### CFS discovery when RS-485 is down at startup

Jacob's `Box` enumerates the CFS units once, when `serial_485` becomes ready. If the RS-485 bridge behind the T113 is down at that moment, no unit answers. The original code then kept an empty unit list until a manual `RESTART`, and `[BOX]: SLOT must select a physical CFS slot` refused every slot command.

K2-OpenHost retries discovery while no CFS is known:
- every 30 s, doubling up to 5 minutes;
- at once when `serial_485` reports `RS-485 link restored`;
- only while idle: not printing or paused, no CFS operation running, not shut down.

When a unit answers, the console says `CFS found after the RS-485 link came back`, and the T-commands and status appear without a restart. Units present at startup are never re-enumerated by this path.

Keep this patch when syncing `box.py` from upstream: look for `REDISCOVERY_MIN`, `_rediscover` and `_link_restored`. Tests are in `test/test_box_openhost_fixes.py`.

On the printer side the [T113 bootstrap](https://github.com/MzTechnology97/k2-openhost-t113-bootstrap) runs these three bridges from the T113's slot B at every boot, installed from the [K2-OpenHost Installer Helper](https://github.com/MzTechnology97/k2-openhost-installer-helper). It runs on the reference printer since 2026-10-06.

## Hardware validation completed

The reference K2 Pro prints every day from this branch. The verified features, with dates, and the open tests are in the [K2-OpenHost test status](https://github.com/MzTechnology97/K2-OpenHost/blob/main/docs/en/TEST_STATUS.md).


## CFS observation mode

The K2 RS-485 bus is shared. Global transport blocking would also affect motor-control and other devices. The K2-OpenHost protection therefore wraps only the CFS/Box layer and blocks non-whitelisted CFS requests before serial transmission while leaving `serial_485.py` available to the rest of the machine.

A hardware-backed reference run of the Jacobean `Box()` class completed:

```text
35 TX
35 RX
0 CRC errors
0 invalid-length frames
0 unmatched replies
0 timeouts
0 send/reader errors
```

A deliberate `0x0D` mutation was blocked before TX.

## CFS print mapping API

Jacob's current CFS workflow separates slicer logical tools from physical CFS slots. K2-OpenHost now carries an additive compatibility layer rather than replacing the hardware-validated Box transport/engine wholesale.

Enable it after `[box]`:

```ini
[box_print_mapping]
```

The helper adds:

```text
BOX_PRINT_INFO FILENAME="path/file.gcode"
BOX_PRINT_START FILENAME="path/file.gcode" MAP="0:1,1:3"
```

and extends `printer.objects.box` with:

```text
print_mapping_version: 1
print_mapping_enabled: true|false
print_info
print_mapping
```

`BOX_PRINT_INFO` is metadata-only. It reads the Orca G-code footer and reports used logical tools plus material/color/profile information. `BOX_PRINT_START` validates an exact logical-tool -> slot map, validates CFS slot availability, loads the Virtual SD file, installs the mapping and then starts it.

The compatibility layer also translates Orca purge-matrix and nozzle-temperature arrays from logical tool indices into the physical-slot indices consumed by the current OpenHost `BoxChangeEngine`. It wraps `PARSE_FLUSH_VOLUMES` so the normal K2 `START_PRINT` macro does not overwrite the translated mapping metadata.

When `observation_mode: true`, the mapping/status API remains visible and `BOX_PRINT_INFO` can be tested, but `BOX_PRINT_START` deliberately refuses to execute CFS mutations.

The companion `mainsail-k2openhost` fork uses this API in the normal Print dialog to present a Jacob/Fluidd-style filament mapping step. `BOX_PRINT_INFO`, live inventory and backend auto-map decisions have been exercised against the real K2 Pro; controlled `BOX_PRINT_START`, real tool-change/runout behavior and a complete supervised print still require staged hardware validation.

### HelixScreen command aliases

K2-OpenHost deliberately keeps the public Flat/Fork CFS contract used by upstream HelixScreen so a HelixScreen fork is not required. The base `box.api_version` remains `1`; K2-OpenHost extensions such as the reusable filament inventory are additive and versioned separately.

The compatibility surface includes the flat `slots[]` payload, `external: true` spool entry, `runout_swap_enabled`, `_BOX_SLOT_SET`, `_BOX_SLOT_CLEAR`, high-level `T<n>` / `BOX_UNLOAD`, plus aliases used by upstream HelixScreen: `BOX_INFO_REFRESH ADDR=<n> NUM=<mask>`, `BOX_ENABLE_AUTO_REFILL ENABLE=0|1`, and `BOX_NOZZLE_CLEAN`. Unknown additive slot fields such as RFID remaining estimates may be ignored by older clients.

## CFS filament inventory and K2-RFID interoperability

K2-OpenHost keeps Jacob's `box.api_version: 1` contract for OrcaSlicer compatibility and advertises the additive library separately as `filament_inventory_version: 2`. The inventory layer adds a persistent filament library on top of the existing slot profiles. The library and slot assignments live in the configured `state_path` (normally `~/printer_data/filament_box.json`) and are published through `printer.objects.box.filaments` and `printer.objects.box.slots`.

With `library_path` (default in `config/k2/macros/box.cfg`: `~/printer_data/config/cfs_filaments.json`) the custom profiles live in their own JSON file:
- it is visible in the Mainsail file manager and in Moonraker backups;
- a replaced file is reloaded automatically or with `_BOX_FILAMENT_RELOAD`;
- profiles from an older state file move there once, with a backup `<state_path>.pre-library`.

Brands are managed from the Mainsail filament library.

Reusable filament profiles contain an ID, material, default color, brand, name, flush/target temperature, optional nozzle min/max range, optional pressure-advance metadata, optional RFID material code and optional Spoolman ID. The target temperature is copied into each assigned slot, so two saved profiles using the same material family may still keep different purge/fallback temperatures. They can be created from the Mainsail **CFS filament library** or from G-code:

```text
_BOX_FILAMENT_SET ID=00014 MATERIAL=PETG-CF COLOR="#202020" BRAND=Generic NAME="Generic PETG-CF" TARGET_TEMP=250 RFID_CODE=00014
_BOX_SLOT_ASSIGN SLOT=1 FILAMENT_ID=00014
_BOX_FILAMENT_DELETE ID=00014
```

A non-RFID slot may also be edited directly with `_BOX_SLOT_SET`. A physical slot with a live RFID record is treated as RFID-managed and manual assignment is rejected until the live tag is no longer controlling that slot. Unknown RFID records are exposed per slot to Mainsail; **Map RFID** opens the filament-library editor prefilled with the tag code and color. Saving a matching custom filament immediately re-resolves the pending RFID record without requiring another scan. The external reader uses the same pending-resolution path. The external spool is a first-class slot and can use the same saved library.

The ID model is intentionally compatible with DnG-Crafts/K2-RFID and Creality's catalog convention. K2-RFID stores a five-character material ID in its database and writes the RFID `filamentId` as a six-character value prefixed with `1`. K2-OpenHost therefore resolves both the saved five-character ID and the corresponding `1xxxxx` RFID value to the same custom filament profile. The color still comes from the RFID record, so one material profile can be used for multiple spool colors. The printer remains read-only for RFID media; writing tags is left to a dedicated writer such as K2-RFID.

RFID resolution order is: Spoolman ID in `reserve` when present, K2-OpenHost custom filament library, saved RFID mapping, then the built-in Creality-compatible catalog. Successful RFID resolution populates the slot automatically and marks its source as `rfid` or `spoolman`.

K2-OpenHost ships `config/k2/cfs_system_filaments.json`, generated from the current DnG-Crafts/K2-RFID `db/k2.json` by `scripts/generate_cfs_system_filaments.py`. The shipped catalog contains the complete Creality + Generic subset (currently 30 Creality and 31 Generic profiles) including material type, target/min/max nozzle temperatures, pressure-advance metadata and RFID material IDs. System profiles are read-only in Mainsail. A separate Creality/K2-RFID `material_database.json` (or the compact K2-OpenHost `materials` JSON form) can still be supplied with `material_database_path`; it extends the system catalog and is reloaded when its mtime changes. When `auto_register_rfid_filaments: true`, inserting a tag whose material ID exists in either catalog automatically creates or reuses the K2-OpenHost library profile. Profile identity is based on brand/name/material, not spool color, so differently coloured tags reuse one material profile while each slot keeps the colour read from the tag. `auto_seed_material_database: true` imports both catalogs at startup.

RFID remaining filament is tracked in two layers. The CFS-reported percentage is retained as `rfid_reported_percent`; K2-OpenHost also keeps an estimated `rfid_percent`/`rfid_remaining_m` from the RFID spool length and `print_stats.filament_used`. `BOX_RFID_SCAN` performs an explicit all-populated-slot scan, while `_BOX_RFID_READ_SLOT SLOT=n` rereads one physical bay on demand. During printing the estimate is decremented from actual positive extrusion usage and persisted periodically and when printing stops. A later hardware reread may lower the estimate but a stale CFS percentage never increases it. CFS firmware that keeps the remaining percentage of type-4 spools live while printing (`box_cfs_runtime` `live_remaining`, today the `v323-cfg5t` lab build) is the reference instead: every change of its value, up or down, restarts the estimate from it, and between its 1 % steps the local consumption keeps lowering it. When that CFS reports no value (255, e.g. after a CFS restart) the local estimate continues alone. `rfid_remaining_source` says which one is in use (`cfs` or `kalico`); `[box] cfs_live_remaining: False` keeps the local estimate on every firmware. `_BOX_RFID_READ_SLOT SLOT=n` forces a single-slot RFID reread and refreshes the hardware percentage. A reread is refused for a slot loaded toward the printhead (the loaded slot, or a slot whose filament the CFS reports fed out): the CFS pulls the filament back past its reader, and with the printhead gears holding it the hub motor stalls (`UNLOAD_MOTOR_BLOCKED`). Unload the slot first. `BOX_INFO_REFRESH` and the all-slot scan skip such a slot with a message. Confirmed runout persists the source estimate at zero and clears its active slot profile after a successful swap (or before pausing when the CFS has positively reported runout but no replacement exists). K2-RFID Windows/Android tags that use the non-unique serial `000001` use a portable fingerprint based on supplier/material/color/nominal length/reserve, so moving a spool between CFS slots preserves its local remaining estimate. If two simultaneously inserted tags are indistinguishable by those fields, the second live instance is deliberately split by slot to prevent the two physical spools from corrupting each other's estimate. The previous slot-scoped estimate format is migrated on first use.

Runout groups are formed from present slots with exactly the same material string and colour. When RFID percentages are known, both automatic print mapping between otherwise equal candidates and runout replacement chains prefer the lowest remaining percentage first; slots without a known percentage are used after known RFID spools. Manual slot selection still remains authoritative for the currently loaded source.

The order can also be set by hand, useful for spools without RFID (a full 1 kg spool, a 300 g one and a nearly empty one):

```text
_BOX_SET_RUNOUT_ORDER ORDER=2,1,0   # physical slots, first used first
_BOX_SET_RUNOUT_ORDER AUTO          # back to the automatic order
```

The order is persisted as the `runout_order` setting. Each slot reports its `runout_rank`, and the strategy shows `manual_order`. The Mainsail Runout swap widget edits it with up/down arrows.

Slot inventory persistence is deliberately event-driven. `filament_box.json` stores both manual and RFID slot assignments plus the RFID remaining estimates (see below). On startup K2-OpenHost performs one CFS slot-presence mask query, restores cached metadata only for occupied bays, and leaves per-tag RFID reads disabled by default. A live present→absent transition clears the corresponding slot immediately; a bay already absent during boot is cleared only after repeated topology confirmation to avoid destroying valid inventory because of a transient RS-485 startup sample. RFID records are read on insertion, explicit per-slot reread, or only when the optional startup-reread setting is enabled.

**Where the state lives.** `state_path` defaults to `~/printer_data/filament_box.json`. It sits outside the `config` folder on purpose (it changes often), so Mainsail's file manager does not show it, and Moonraker backups take it from there. The custom filament library is the separate `library_path` file in `config/`. A `filament_box.json` inside `config/` is not used by anything.

**RFID remaining estimates.** Many tags carry no spool serial: the stock ones with `000000`, and K2-RFID apps that write `000001`. Two spools with the same brand, material, color and length then have identical tags, and the earlier release made a new spool inherit a used one's estimate, down to 0%.

How the estimate is kept now:
- **Physical CFS slots, tag without serial:** the estimate belongs to the bay occupancy.
  - While the spool stays in the bay (restart, manual reread), its estimate is kept.
  - Once it is removed, its estimate is dropped. The next tag read, which the CFS makes on every insertion, starts a new estimate at 100% in any slot (or lower, if the CFS reports a lower remaining).
- **Tag with a real serial:** the estimate still follows the spool across slots.
- **External spool reader:** it has no removal event, so it keeps the earlier behaviour.

To correct an estimate by hand, `_BOX_RFID_SPOOL_NEW SLOT=<n> [REMAINING=<percent>]` sets the spool in slot `n` (0-based, like `_BOX_RFID_READ_SLOT`) to 100% or to the given percentage, for that slot only. It is refused for a slot that is feeding the current print.

A spool read with a saved estimate under 5% prints a reminder of both options.

Keep these patches on upstream syncs of `box.py` (they are in `box_rfid_estimates.py`, see [Where the Box code lives](#where-the-box-code-lives)): look for `RFID_LOW_ESTIMATE_HINT`, `_next_rfid_spool_serial` and `cmd_rfid_spool_new`.

### CFS notifications

Box hands CFS events to the G-code macro named by `notify_macro` (default `_BOX_NOTIFY`, in `config/k2/macros/box.cfg`; empty = off) with `EVENT`, `TITLE` and `MESSAGE`. The macro runs from a reactor callback, after the command that raised the event, so a slow or failing macro never blocks the swap or the pause; a failure is only logged.

| `EVENT` | When |
|---|---|
| `runout_swap` | A runout was handled by switching to the next spool of the group |
| `runout` | A runout with no replacement: the print pauses |
| `clog` | Clog detection paused the print |
| `cfs_error` | The CFS reported an error during a change |
| `rfid_unknown` | A tag that neither the CFS nor a vendor decoder recognised |
| `low_filament` | At print start, a mapped spool may not hold enough filament for the job |
| `humidity` | At print start, a mapped spool sits in a CFS more humid than its material tolerates |

The shipped `_BOX_NOTIFY` keeps the events listed in `variable_events` and forwards each one to:
- **Mobileraker** (`mobileraker_companion`): `MR_NOTIFY:title|message` in the console, shown as a phone notification;
- **moonraker-telegram-bot**: `RESPOND PREFIX=tgnotify MSG="title: message"`.

Turn either off with `variable_mobileraker: False` / `variable_telegram: False`, or replace the macro body with your own (apprise, a webhook through `[gcode_shell_command]`, ...). The companion must be installed and configured separately.

### Humidity warnings per material

Every CFS reports its relative humidity (`humidity_pct` of each unit in the Box status). Each CFS slot carries the `humidity_pct` of its unit. With `humidity_warnings: True` (default) it also carries the `humidity_limit_pct` of its material, and the print-start mapping (Mainsail start dialog, `BOX_PRINT_INFO`, automatic mapping) adds a `humidity` warning when a mapped spool exceeds its limit. The print is not blocked.

Default limits (%), by material family: PVA/BVOH 20, PA/PA-CF 25, PC 35, TPU 40, PETG-CF 45, PETG/ABS/ASA/PCTG/HIPS/PLA-CF 50, PLA/PP 55. A material not in the table has no limit. Override single materials in `[box]`:

```ini
humidity_limits: PA:15, PLA:45
```

### Where the Box code lives

`box.py` is the Box object. Parts that do not need the read cycle or the motion code are separate modules, imported by `box.py`:

| Module | Content |
|---|---|
| `box_materials.py` | Per-material tables without Klipper dependencies: reference spool lengths (`DEFAULT_SPOOL_LENGTH_M`), humidity limits (`DEFAULT_HUMIDITY_LIMIT_PCT`), `parse_humidity_limits` |
| `box_rfid_estimates.py` | `BoxRfidEstimates`, mixin of `Box`: spool identity keys, remaining estimates, persistence, `_BOX_RFID_SPOOL_NEW`, `_BOX_RFID_REMAINING_DIAG` |
| `box_rfid_vendors.py` | `BoxRfidVendors`, mixin of `Box`: Bambu and third-party tag profiles, vendor decoder runs and the known-tag fast path, `_BOX_RFID_ASSOCIATE`, `_BOX_RFID_FALLBACK_CACHE` |
| `box_rfid_fallback.py`, `box_rfid_bambu.py`, `box_rfid_mifare.py` | Vendor decoder registry and decoders |

The mixin methods moved from `box.py` unchanged (`self` is the `Box`). `box.py` re-exports the moved names, so `from extras.box import DEFAULT_SPOOL_LENGTH_M` keeps working. `Box._init_rfid_state()` sets every RFID runtime field; test fixtures that build a `Box` without `__init__` call it.

### CFS runtime configuration (`box_cfs_runtime`)

`klippy/extras/box_cfs_runtime.py` changes CFS motion parameters at run time, on a CFS firmware with the runtime-config API: v3.13 (API v1, the six feeder/hub speeds) or v3.14 and later (API v2, also the advanced load/unload timings and the RFID motion parameters). It is separate from `box.py` and talks to the CFS through the `serial_485` queue (command `0x57`). With the stock CFS firmware it reports `supported: false` and does nothing.

- Values live in the CFS RAM only: nothing is written to the CFS EEPROM or to RFID tags. The firmware range-checks them and refuses a change while its stock RFID task is busy.
- `[box_cfs_runtime]` in `macros/box.cfg` lists the parameters with their stock values. Only the uncommented ones are configured; with `auto_apply: true` they are sent again whenever the RS-485 link comes up (after a CFS or MCU power cycle), retrying for a few seconds while the CFS does not answer yet. The generic profile ships the section commented out.
- Commands: `BOX_CFS_CONFIG_INFO` (values, changed ones marked), `BOX_CFS_CONFIG_SET PARAM=<name> VALUE=<n>`, `BOX_CFS_CONFIG_RESET [PARAM=ALL]`, `BOX_CFS_CONFIG_APPLY` (send the configured values again).
- Status `box_cfs_runtime`: `supported`, `protocol_version`, `parameter_count`, `override_mask`, `configured_overrides`, `values`, `last_error`.

On the reference printer (CFS firmware v3.13, 2026-10-09) it applies the six stock speeds at start.

### OrcaSlicer preset ID per filament

OrcaSlicer selects a filament preset by its `filament_id`. Every CFS filament gets one in `box_orca.py`, without renaming anything: the filament's own ID, name, brand and RFID codes remain the keys of RFID matching and remaining-filament tracking.

- **Default**: `config/k2/orca_k2pro_filament_ids.json`, generated by `scripts/generate_orca_filament_ids.py` from OrcaSlicer's profiles at a pinned revision (`source`). It holds the K2 Pro preset of each catalog filament (`01001` Hyper PLA → `OFCZsqXg`, "Hyper PLA @K2 Pro-all"; 49 of the 61 catalog filaments have one), the generic preset per material, and every OrcaSlicer system filament usable on the K2 Pro (Creality `@K2 Pro-all` and OrcaFilamentLibrary `@System` for all printers, 280 presets). A profile outside the catalog gets the preset named like it; a Bambu tag profile gets the library product (`Bambulab PETG HF` → "Bambu PETG HF @System"). OrcaSlicer re-minted its IDs after 2.4.2 (ids now `OF…`, before the Creality codes): regenerate the table when OrcaSlicer releases.
- **Override**, for any filament including the read-only system profiles: `_BOX_FILAMENT_ORCA_ID ID=<filament> ORCA_ID=<id>` (`RESET=1` goes back to the default; without either it reports the current value), or Mainsail's library. Overrides are kept in the library file under `orca_filament_ids`, apart from the profiles, and are dropped with a deleted custom profile.
- **Status**: each entry of `filaments` carries `orca_filament_id`, `orca_filament_id_default`, `orca_filament_id_custom` and `orca_preset`; each slot carries `orca_filament_id` (its profile's, else the generic preset of its material); `orca_presets` lists the presets for the Mainsail picker. Moonraker's `lane_data` gets `orca_filament_id` per lane; `filament_id` keeps the CFS filament ID.

Released OrcaSlicer still picks the generic preset per material for Moonraker printers; the ID is used once OrcaSlicer reads it from the lane ([OrcaSlicer PR #16208](https://github.com/OrcaSlicer/OrcaSlicer/pull/16208)). `orca_filament_ids_path` in `[box]` points to another table.

### Pressure advance and maximum flow per filament

Custom filaments, generic materials and slot profiles carry two optional values:
- `pressure_advance`;
- `max_flow`, the maximum volumetric flow in mm³/s.

**Where a slot's value comes from,** first match wins:
1. the slot's own profile;
2. its library filament;
3. the generic material (`_BOX_MATERIAL_SET`);
4. for `max_flow` only, the OrcaSlicer "Generic <material> @K2 Pro-all" value shipped in `DEFAULT_MAX_FLOW` (PLA 12, PETG 16, PETG-CF 10, ABS 16, TPU 2 mm³/s, …).

Each slot in `printer.objects.box.slots` reports `pressure_advance`, `max_flow` and the source of each (`*_source`).

**Pressure advance on load.** When a slot is loaded (`BOX_LOAD`, a tool change, a runout swap), the box sets the extruder's pressure advance to the slot's value, keeping `smooth_time`:
- A slot without a value goes back to the `printer.cfg` value.
- **The slicer wins when it sets PA itself.** If the print file's metadata says `enable_pressure_advance` for that filament (OrcaSlicer then writes `SET_PRESSURE_ADVANCE` in the file), the box leaves pressure advance to the file, and the stored profile value is not changed.
- `apply_pressure_advance: False` in `[box]` turns this off.

**Max flow from the slicer.** At a load during a print, the file's `filament_max_volumetric_speed` for that filament is saved. The box reads the file's metadata once per print, or uses what `PARSE_FLUSH_VOLUMES` read. The value goes:
- into the custom library filament, or into the slot profile for a manual or read-only catalog profile;
- only when neither has its own value.

**Commands.** An empty value clears the field:

```text
_BOX_FILAMENT_SET ID=90002 MATERIAL=PETG-CF ... PRESSURE_ADVANCE=0.040 MAX_FLOW=15
_BOX_MATERIAL_SET MATERIAL=PLA PRESSURE_ADVANCE=0.032 MAX_FLOW=20   # TARGET_TEMP only for a new material
_BOX_MATERIAL_SET MATERIAL=PLA MAX_FLOW=
_BOX_SLOT_PA_SET SLOT=0 PRESSURE_ADVANCE=0.040   # into the slot's filament profile, e.g. after a printed test
```

The K2-RFID catalogs read `max_flow` (compact form) or `kvParam.filament_max_volumetric_speed` (Creality form).

**Import from OrcaSlicer.** `scripts/k2_orca_filament_import.py` runs on the PC with OrcaSlicer and copies `filament_max_volumetric_speed` from the presets to the custom library profiles:

```text
python scripts/k2_orca_filament_import.py --printer http://<host>:7125          # list only
python scripts/k2_orca_filament_import.py --printer http://<host>:7125 --apply  # send
```

- It reads the system and user presets and resolves `inherits`.
- **Names must match exactly,** once normalised: printer suffix dropped, Bambu / Bambulab / Bambu Lab alike. A near match could copy another product's value. Among equal names it prefers this printer's presets (`--printer-hint`, default K2), then user presets. The material must agree.
- A profile that already has a max flow is kept (`--overwrite` replaces it), and system profiles are never changed.
- Pressure advance is never copied.

For the load cell calibration, `Box.save_slot_pressure_advance(slot, value)` stores a calibrated value:
- into the slot's custom library filament (and the slots that use it);
- otherwise into the slot profile.

It then applies the value.

## HelixScreen compatibility

K2-OpenHost deliberately keeps compatibility with **both** the original/upstream HelixScreen CFS implementation and Jacob10383's experimental `feat/k2-box-fork-support` branch, without requiring a K2-OpenHost-specific HelixScreen fork. The original implementation expects the stock Creality nested `box` schema, while the experimental branch can also understand the Flat/API-v1 Box contract. Mainsail and Jacob's Orca integration use the richer K2-OpenHost flat API. The backend therefore publishes both representations and accepts both command dialects at the same time.

- `box.api_version` stays exactly `1`; K2-OpenHost extensions use separate version fields.
- `box.slots[]` remains the canonical K2-OpenHost flat slot list for Mainsail/Orca, including inventory, RFID percentage and estimated remaining length.
- In parallel, `box.T1`..`box.T4`, `map`, `same_material`, `auto_refill`, `filament_useup` and `filament` mirror the stock K2 shape consumed by upstream HelixScreen. Each unit exposes `color_value`, `material_type`, `remain_len`, `vender`, environment values and the active A/B/C/D lane.
- Manual K2-OpenHost slot metadata is projected into the stock-compatible nested fields as well. This means an untagged slot manually assigned in Mainsail remains visible to HelixScreen without a Helix-specific database or fork.
- HelixScreen's `BOX_MODIFY_TN` and `BOX_MODIFY_TN_DATA ... PART=color_value` commands are accepted. Tool mapping is persisted in K2-OpenHost and the T0..T15 fallbacks honor that map when no per-print `BOX_PRINT_START` map is active.
- The stock K2 command envelope emitted by HelixScreen (`BOX_SAVE_FAN`, `BOX_MODE_WAIT`, `CR_BOX_*`, etc.) is accepted. OpenHost deliberately collapses those steps onto the already validated high-level change/unload engine so the stock envelope does not duplicate purge, cut or RS-485 operations.
- The current `feat/k2-box-fork-support` branch deliberately gives the nested `T1` stock schema precedence if a payload contains both nested and flat representations. With K2-OpenHost's dual payload this means that branch currently follows the same stock-compatible path as original HelixScreen. If upstream later prefers the Flat/API-v1 path, the native Fork commands (`T<n>`, `BOX_UNLOAD`, `_BOX_SLOT_SET`, `_BOX_SLOT_CLEAR`) remain available as well.
- K2-OpenHost publishes the occupied CFS slots to Moonraker's `lane_data` namespace (`publish_lane_data`, see OrcaSlicer below), the AFC/Happy Hare convention that HelixScreen also reads. No HelixScreen-specific fields are needed in `filament_box.json`, and HelixScreen keeps its own override merge logic unchanged.
- The [T113 bootstrap](https://github.com/MzTechnology97/k2-openhost-t113-bootstrap) installs upstream HelixScreen on the printer screen, pointed at this host's Moonraker.

This compatibility layer is additive: current Mainsail, Orca and the K2-OpenHost filament inventory continue to use the flat API, while HelixScreen sees the stock K2 contract it already supports.

## OrcaSlicer direct CFS printing

**Official OrcaSlicer (2.3.2 and later), filament Sync:**
- `box_lane_data.py` keeps one `lane<N>` entry per occupied physical slot in Moonraker's `lane_data` namespace, with `lane`, `material`, `color`, `nozzle_temp`, `spool_id`, `name`, `vendor` and `filament_id`;
- the Sync button in OrcaSlicer fills its filament list from these entries;
- writes run in a background thread and send only what changed;
- `publish_lane_data: false` in `[box]` turns it off;
- OrcaSlicer 2.4.2 sends a placeholder API key that Moonraker rejects; the [K2-OpenHost OrcaSlicer guide](https://github.com/MzTechnology97/K2-OpenHost/blob/main/docs/en/ORCASLICER.md) has the nginx fix.

**Jacob10383's OrcaSlicer fork:**

Jacob10383's OrcaSlicer fork detects `box.print_mapping_version == 1`, queries `printer.objects.box`, uploads without auto-start, asks the printer to inspect the stored G-code with `BOX_PRINT_INFO`, and starts it with `BOX_PRINT_START` plus the selected logical-tool to physical-slot map. K2-OpenHost deliberately keeps `print_mapping_version: 1`, so this path is protocol-compatible without a stock Creality mapping endpoint.

For an ordinary Moonraker print start, K2-OpenHost also has an optional backend auto-mapper:

```ini
[box_print_mapping]
auto_map_prints: true
auto_map_block_unresolved: true
```

The auto-mapper uses material family plus perceptual OKLab color matching derived from Jacob's Orca mapping logic. Exact Orca profile-name matches remain strongest; when the slicer name is not present in the slot inventory, an otherwise compatible `Generic` profile is preferred over an unrelated vendor profile with the same material/color. The same suggestion is published in `box.auto_mapping` when `BOX_PRINT_INFO` inspects a file, so Mainsail and the firmware share one mapping decision path. On the validated K2-OpenHost profile `auto_map_prints` is enabled; a normal Orca/Moonraker print start installs the mapping before the first `T` command. If any used tool cannot be resolved, the start is rejected rather than silently printing from the wrong spool. Explicit `BOX_PRINT_START` mappings always take precedence.

Mapping rules added on 2026-10-04:
- **Warnings that never block.** `mapping_warnings` (also in `box.auto_mapping.warnings`, logged to the console) reports:
  - `low_filament`: the estimated need, `length_mm/1000 * 1.1 + 1` m, is more than the slot plus its same-material, same-colour runout partners hold;
  - `low_filament_live`: the same check repeated every minute during the print. It is added when a tool becomes short and dropped when it no longer is (for example after loading a fuller spool). The console reports it once per tool and slot.
    - With one tool, the need is the slicer length with its margin minus `print_stats.filament_used`, which is exact.
    - With several tools the per-tool use is unknown, so the need is scaled by the remaining file progress and marked `estimated`.
    - The detail of every mapped tool is published in `box.filament_check`: `active`, and `tools[]` with `tool`, `slot`, `needed_m`, `available_m`, `includes_swap`, `estimated` and `short`.
  - `material_variant` and `material_mismatch`.
- **Strict variants.** A base material is never auto-mapped onto its filled variant (CF, GF, KF and AF fillers): a PETG print does not start on PETG-CF because no similar PETG is loaded. The loaded-filament fallback also requires a compatible material.

Hardware-backed metadata validation on `cubo.gcode` detected PETG tools T0/T1. With a temporary black PETG profile on physical slot 1 and cyan PETG profile on slot 2, `BOX_PRINT_INFO` produced `auto_mapping: {0:1, 1:2}`; after the temporary profiles were removed the same file returned both tools unresolved, confirming the fail-safe behavior without starting a print.

## Motor-control startup policy

The CM5 can become ready before the K2 motor controllers. The OpenHost integration therefore uses an explicit startup delay plus multiple retries instead of treating the first missing response as a permanent failure. Hardware restart testing demonstrated successful recovery on later attempts.

**When every attempt fails.** This happens, for example, when the RS-485 bridge behind the T113 is down while Klipper starts (`retries`, 8 by default, every `retry_delay` seconds). The earlier release then stayed failed until `MOTOR_RETRY_STARTUP` or a Klipper restart, with homing blocked. Now the startup is tried again:
- at once when `serial_485` reports `RS-485 link restored`;
- otherwise every 30 s, doubling up to 5 minutes, one attempt each. The motors send no traffic while failed, so without this nobody would notice the bus coming back unless a CFS rediscovery talks to it.

It runs only while idle (not printing or paused, not homing) and never after a shutdown. Only the first final failure is shown in the console; later recovery failures go to the log. A recovered startup says `Motor control startup succeeded after the RS-485 link came back`. `MOTOR_RETRY_STARTUP` still works as before.

Keep this patch on upstream syncs of `motor_control.py`: look for `STARTUP_RECOVERY_MIN`, `_startup_recovery_handler` and `_handle_serial485_link_restored`.

The production transport must have exactly one owner per UART/gadget endpoint. A duplicate GS2 bridge was discovered during the experimental Cartographer multiplexing work and caused RS-485 instability; after returning to a single bridge, motor-control operation returned to normal.

## Losing a serial link behind the T113

The external host sees the K2's three buses as USB gadget serial ports bridged by the T113 (ttyGS0 → Main MCU, ttyGS1 → Nozzle MCU, ttyGS2 → RS-485). Measured on the development K2 Pro, in standby, on 2026-10-04:

| What was lost | What the host did | Why it is safe or not |
| --- | --- | --- |
| Main or Nozzle MCU bridge | shutdown after 5.2 s: `Lost communication with MCU 'nozzle_mcu'` | Klipper's own MCU protocol notices. Heater outputs are configured with a 3 s `max_duration`, so an MCU that stops getting host updates turns its heaters off by itself. |
| RS-485 bridge (CFS, X/Y motor boards) | nothing: Klipper stayed `ready`, `motor_ready` stayed true, only request timeouts in the log | a print would go on with the CFS and the motor diagnostics silent |

Notes from those tests:
- An MCU that lost its link may not be in shutdown: it never received the command. The first `FIRMWARE_RESTART` can then fail with `Failed automated reset of MCU`. Here a second one worked; a power cycle of the MCU rail (below) always resets the MCUs cleanly.
- Motor faults still stop the printer during an RS-485 outage. The stall pins go to the Main and Nozzle MCUs, not to RS-485, and a stall whose protection query fails is handled as an unverified fault (X/Y shutdown).
- When the RS-485 bridge comes back, traffic resumes on its own, with no restart.

### RS-485 link watchdog (`serial_485`)

`[serial_485 serial485]` now tracks whether any device on the bus answers.

**When the link counts as lost:** no device has answered for `link_lost_timeout` seconds (10 by default) and at least `link_lost_timeouts` requests in a row timed out (3). A single absent device, such as a CFS that is not connected, does not count while the others answer.

**What happens then:**
- **During a print:** `link_lost_action` applies.
  - `pause` (default): the print is paused the same way the extruder fault pause does it; resume once the link is back.
  - `warn`: only reports. The print goes on with the CFS runout and feed handling and the motor diagnostics blind.
  - `cancel`: runs `CANCEL_PRINT`. With the K2 profile this turns the heaters off and parks the toolhead, and needs no RS-485.
  - `shutdown`: stops Klipper.
- **When idle:** only a console warning.
- **Always:** the event `serial_485:link_lost` is sent.

**When it comes back:** the first answer from any device logs `RS-485 link restored` and sends `serial_485:link_restored`.

**Status:** `serial_485 serial485` and `SERIAL_STATUS` add:
- `link_state` (`unknown`, `ok`, `degraded`, `lost`);
- `link_ok_age`, `consecutive_timeouts`, `link_lost_count`, `link_lost_for`, `link_lost_action`;
- `print_session`: the counters since the current print started (`started`, `duration_s` and `deltas`: requests `tx_frames`, answers `rx_frames`, `timeouts`, `crc_errors`, `invalid_len`, `unmatched`, `stale_dropped`, `send_errors`, `reader_errors`, `disconnects`, `link_lost`). It is `null` when no print is running. Pausing and resuming is the same print;
- `last_print_session`: the same for the last finished print, with its `result` (`complete`, `cancelled`, `error`, `standby`).

When a print ends, a summary is written to the log and the console, for example `RS-485 during the print (complete, 18 h 44 min): 412000 requests, 411990 answers, 10 timeouts, 0 CRC errors, ...`.

### The T113 from Kalico (`[k2_t113]`)

`config/k2/macros/k2_t113.cfg` talks to `k2oh-ctl`, the control service of the [T113 bootstrap](https://github.com/MzTechnology97/k2-openhost-t113-bootstrap) (slot B). Every request runs in a worker thread, so the reactor never waits for the network. With `host` empty the section does nothing; the installer helper fills in `host` and copies the shared token to `token_file`.

| G-code | Effect |
| --- | --- |
| `BOARD_STATUS` | last T113 telemetry: slot, MCU power, SoC temperature, uptime, UDISK, USB gadget, bridges |
| `BUZZER [MS=200] [COUNT=1]`, `M300 [P<ms>]` | the printer buzzer (GPIO164, fixed tone). `M300` is registered only if no macro defines it. |
| `USB_BRIDGES_RESTART CONFIRM=1` | restarts the three USB bridges. It takes under 5 s, so Klipper stays connected (tested). |
| `SCREEN_RESTART` | restarts HelixScreen |
| `MCU_POWER_CYCLE CONFIRM=1` | cuts the MCU rail (GPIO140) for 2 s with the bridges stopped, then `FIRMWARE_RESTART`. It also works while Klipper is shut down. Tested: ready in 9 s, CFS in 16 s, motors in 21 s. |

The T113 refuses the power cycle and the bridge restart unless the host's Moonraker reports a known idle print state. When Klippy is already shut down, these G-codes pass `force`, which the T113 accepts only in that state.

| Option | Default | Effect |
| --- | --- | --- |
| `estop_on_shutdown` | `m112` | an emergency stop (M112, the UI's stop button) also acts on the MCU power rail, so heaters and motors lose power even if an MCU stopped answering. `any`: every shutdown does. `off`: nothing. |
| `estop_power` | `cycle` | `cycle`: the rail comes back after 2 s, so the MCUs restart from reset with every output off, ready for `FIRMWARE_RESTART`. `off`: it stays cut until the power device or `MCU_POWER_CYCLE` turns it on. |
| `sound_print_complete`, `sound_pause`, `sound_error`, `sound_cancel`, `sound_shutdown`, `sound_rfid` | see `k2_t113.cfg` | buzzer patterns, `on,off,on,...` in ms (at most 16 steps, 10 s); empty = silent |
| `auto_power_cycle` | `False` | after `Lost communication with MCU` while no print was running, power-cycle the MCUs and restart, at most once every 10 minutes |

`get_status` (`k2_t113`) carries `enabled`, `connected`, `age`, `error`, `telemetry`, `last_action` and the sounds.

**Buzzer sounds:** like the stock firmware, the buzzer plays on:
- print state changes: printing → complete, printing → paused (also a filament runout pause), printing or paused → error, printing or paused → cancelled;
- a Klipper shutdown or emergency stop;
- an external spool RFID read, from the reader or from `RFID_READER_READ` in the UI.

Each sound is a pattern of beeps and pauses, so finished, pause and error sound different. Try them with `BUZZER SOUND=print_complete` (`pause`, `error`, `cancel`, `shutdown`, `rfid`) or any pattern with `BUZZER PATTERN=200,100,200`. Macros can use `BUZZER` too.

**External RFID beep:** `[external_rfid_reader] beep_backend` can be `local` (the stock PWM buzzer on the host board), `t113` (through `[k2_t113]`) or `none`. `config/k2/box.cfg` sets `t113`, because on OpenHost the buzzer is wired to the T113, not to the host.

The MCU power rail is also available as a Moonraker power device; the installer helper writes it.

## Motor readiness

`motor_ready` only says that startup finished. `motor_control.readiness.<axis>` says what was verified on the way, without reading hardware from `get_status`.

| field | meaning |
| --- | --- |
| `reachable` | the axis answered target discovery in this startup |
| `parameters.state` | `verified`: every `motor_control.cfg` override read back equal to its value; `degraded`: some read, write, apply or readback failed or differed; `failed`: the overrides could not be applied at all; `unknown`: not checked yet |
| `calibration.state` | `read`; `suspect`: the electrical offset is near 0; `read_failed`; `unknown` |
| `configured` / `calibration_verified` | `parameters.state == verified` / `calibration.state == read` |
| `operational` | startup finished and the axis is not blocked by the policy |
| `degraded` | operational, but parameters or calibration are not verified |
| `reasons` | short texts for everything that is not verified |

Problems are listed as `critical_problems`, `diagnostic_problems` and `unclassified_problems`. Each entry has `key`, `op`, `target`, `read`, `error` and `confirmed_mismatch`.

**Critical overrides:** control-loop gains and filters (`controller_pos/spd/cur_loop_*`, `controller_cur_filter_*`, `controller_leso_*`) and protection thresholds (`protection_param_prt_*`, `pos_over_limit_*`, `encoder_mutation_*`, `power_voltage_min`, `mcu_temp_max`, `err_code_mask`). They set how the closed loop behaves and when a fault trips.

**Diagnostic overrides:** `protection_param_protect_report` and `protection_param_warning_code_mask`, which only change what is reported.

**Unclassified overrides:** any other key keeps the previous behaviour, a warning only.

**Override policy** (`override_policy` in `[motor_control]`, default `block`):
- `block`: startup fails, and retries, only when a critical override is confirmed wrong. A confirmed wrong value means a write failed after reading a different value, or the readback after writing differs. This is the case, for example, when a motor firmware update rejects a value. Read, verify or apply errors leave the value unknown and do not block.
- `warn`: problems are warnings and the axis runs `degraded`.

**Calibration policy** (`calibration_policy`, default `block`): `override_policy` checks the tuning values in `motor_control.cfg`, not the motor calibration. This separate gate checks the calibration:
- `G28` refuses to home X or Y while that motor's calibration from this startup is `suspect` (electrical offset near 0, as on a board that was never calibrated) or could not be read.
- Homing an uncalibrated closed-loop motor can crash the printhead into the frame.
- The refusal names the axis and the fix. The event `homing_blocked` is logged, and `readiness.<axis>.homing_blocked` is true.
- Fix it with a motor calibration (below). After a successful `MOTOR_CALIBRATE` the calibration is read again, so the block clears without a restart.
- If you know the values are right, `MOTOR_ACCEPT_CALIBRATION AXIS=X` accepts them until the next motor startup.
- `warn`: only the startup warning, no block.

### Motor calibration

From Jacob's [calibration guide](https://jacob10383.github.io/k2-plus-custom-firmware/calibration/#motor-calibration), with the OpenHost power cycle.

**When to calibrate:**
- the startup or a refused `G28` says a motor is not calibrated;
- after a motor board or motor firmware change;
- when troubleshooting print or motor problems.

Check the current values first with `MOTOR_STATUS REFRESH=1`. A calibrated motor shows an offset of hundreds of pulses: the development K2 Pro reads X 443, Y 164 and E 508.

**X and Y**, one axis at a time:

```text
MOTOR_CALIBRATE AXIS=X
```

The first run calibrates nothing. It turns the motors off and asks you to put the printhead near the middle and the bed at the bottom. Move them there by hand, then run the same command again. Repeat with `AXIS=Y`.

**Extruder (E)**, in two stages, with the filament unloaded:

```text
MOTOR_CALIBRATE AXIS=E STAGE=encoder
MCU_POWER_CYCLE CONFIRM=1
MOTOR_CALIBRATE AXIS=E STAGE=offset
```

Jacob's guide says to power-cycle the printer between the two stages. On OpenHost, `MCU_POWER_CYCLE CONFIRM=1` power-cycles the MCU rail, which includes the extruder board, and restarts Klipper, so the host and the T113 keep running. Without `[k2_t113]`, switch the printer off and on.

**Afterwards:** `MOTOR_STATUS REFRESH=1` should show the new offsets and no `UNSAFE`, and `G28` works again.

**Tuning is unchanged.** Edit the values in `motor_control.cfg` and restart: the overrides are read, written when different, applied and read back exactly as before. A tuned value that the board accepts is `verified` under both policies.

**Calibration ids 9 and 25:**
- 9 is `param_elec_offset`. A value near 0 may be an uncalibrated motor, so it is reported as `suspect`.
- 25 is `param_elec_offset_err_deg`, the residual error of the calibration. Near 0 is a good result, so it is reported raw and no longer triggers the near-zero warning.

Every startup or retry resets readiness.

### Nozzle transport for the E motor

X and Y talk over the shared RS-485 bus: its counters are in `serial_485` and cover every device on that bus. E talks through the Nozzle MCU's transparent transport (`transparent_send` / `transparent_response`), which has its own counters in `motor_control.nozzle_transport`.

| field | meaning |
| --- | --- |
| `configured` / `busy` | the transparent command is registered / a send is in progress |
| `sends` | calls from the motor firmware client: one logical command attempt each, because the client owns retries and calls again |
| `wire_attempts` | `transparent_send` commands on the Nozzle link; a send with `attempts=N` makes up to N |
| `responses` / `timeouts` | wire attempts answered / not answered before the host deadline |
| `no_response` | sends whose every wire attempt timed out |
| `busy_rejections` | sends refused because another send was in progress |
| `send_errors` / `protocol_errors` | the host could not send / the answer had an unexpected payload type |
| `last_result`, `last_error`, `last_at` | the latest outcome (monotonic time; raw bytes scrubbed) |
| `latency_ms` | `last`, `min`, `max`, `avg` from send to response, on answered wire attempts |

**Timeouts:** the device timeout (`timeout_ms` sent to the Nozzle MCU, from the command timeout) differs from the host wait. The host waits `max(timeout + 0.25 s, 0.5 s)` unless a `response_timeout` is given.

**Response matching:** the protocol has no transaction id. A response counts only if the MCU stamped it after the current query started (`#sent_time`). The callback is removed when the wait ends, so a response that arrives later is not counted and cannot be attributed. One send at a time is enforced by `busy`.

**Budget:** this adds no traffic. The temperature poll reads one axis every 6 s (E every 18 s) and the protection poll runs every 60 s; these counters only describe that traffic. Timeouts, retries and polling are unchanged.

### Motor event history

`motor_control` keeps a bounded, in-memory history of protection events and recovery steps, so a pause or recovery can be explained after the fact. The cached fault itself is cleared after a confirmed recovery; the history is not.

| type | when |
| --- | --- |
| `fault_detected` / `warning_detected` | a valid protection answer reports an error or a warning |
| `query_failed` | a protection query timed out or was unverified |
| `policy_shutdown` / `policy_recover` / `policy_homing_abort` / `policy_startup_cleanup` | the action chosen for a confirmed error (X/Y shutdown, E pause and clear, abort during homing, deferred clear during startup) |
| `pause_requested` | the extruder fault paused the print |
| `clear_requested` | a clear was sent; `result: not_acknowledged`, because the command has no ACK |
| `clear_confirmed` / `clear_persistent` | the next valid query found the axis healthy, or still faulted |

Each event has:
- `seq`, `type` and `axis`;
- the codes with their labels;
- `source` (`periodic_poll`, `stall_pin:<n>`, ...) and `context` (`startup`, `homing`, `printing`, `paused`, `idle`);
- `result`, `error` and `session`;
- `at` and `last_at` (reactor monotonic seconds), `wall` (wall-clock time of the first occurrence) and `count`.

An event identical to the previous one of the same axis is not repeated: its `count` and `last_at` grow. An unchanged fault seen by every 60 s poll is therefore one line.

**Limits:**
- `event_history` in `[motor_control]` sets the size: 50 by default, 10 to 500. The oldest events drop out first.
- Nothing is written to disk.
- A new startup session starts a new deduplication.

**Reading it:**
- `get_status` carries the newest 20 events (`motor_control.events`), with no I/O.
- `MOTOR_EVENTS [COUNT=n]` prints the history.
- `MOTOR_EVENTS VERBOSE=1` prints it as JSON for a report. Error texts have raw packet bytes replaced by `<hex>`; there are no serial numbers or credentials.

### Cached override and calibration values

`motor_control.param_cache` keeps the last value read from each motor board, so clients and `MOTOR_STATUS` do not send packets to show them.

Per axis it holds:
- `overrides.<key>`: `target`, `read`, `match` (true, false, or null when unknown), `error`, `phase` (`read`, `write`, `verify`, `skip`), `source`, `at`, `session`, `age` and `current`;
- `apply_error`, when the apply command after writes failed;
- `calibration`: the `summary` (state, values, errors, suspect keys), `source`, `at`, `age` and `current`.

Each part is filled by:

| source | when |
| --- | --- |
| `startup` | the startup override apply and calibration read |
| `manual` | `MOTOR_CFG_OVERRIDE_STATUS` |
| `refresh` | `MOTOR_STATUS REFRESH=1` |

No write is made to fill the cache. A value from `motor_control.cfg` or the registry is only a `target`, never a readback. Every startup or retry opens a new session: older values stay, with `current: false`.

**`MOTOR_STATUS`:**
- By default it shows the cached calibration, with `cached Ns ago (source)`, and reads nothing.
- `MOTOR_STATUS REFRESH=1` rereads calibration only: 2 parameters per axis, as before this change. It stops starting new axes after 6 s, so one silent axis cannot hold the G-code queue for every axis's retries; skipped axes say so.
- `VERBOSE=1` still prints the JSON, with `calibration_source: cache|refresh`.

`MOTOR_CFG_OVERRIDE_STATUS` still reads every override from the boards, and now also updates the cache.

## Motor MCU temperatures

`motor_control` reads the MCU temperature of X, Y and E (GET index 17), one axis every 6 s, so each axis is read every 18 s. The polling is unchanged; subscriptions never send packets.

**Standard temperature sensors:** each motor MCU can be declared as a normal temperature sensor. It then appears in the UI's sensor list like the host temperature (`CM5-temp`):

```ini
[temperature_sensor motor_X_MCU]
sensor_type: motor_mcu   # K2 Pro closed-loop motor board MCU
motor_axis: x            # x, y or e
```

- `config/k2/macros/motor_control.cfg` declares X, Y and E.
- The sensor takes its value from `motor_control`'s polling, so it adds no bus traffic.
- Optional `min_temp` / `max_temp` shut the printer down outside the range, as for `temperature_host`.
- The `motor_mcu` type is registered in `klippy/extras/temperature_sensors.cfg` (`motor_mcu_temperature.py`).

**Full sample:** `motor_control.temperatures.<axis>` carries the sample with its validity. The standard sensors keep the last value, so graphs stay continuous; the `state` below says whether it is current.

`state` is one of these, checked in this order:

| state | meaning | valid |
| --- | --- | --- |
| `stopped` | the monitor is not running (startup, retry, shutdown) | no |
| `failed` | the last read in this session failed | no |
| `never` | no read has ever succeeded | no |
| `previous_session` | the value was read before the last stop/start | no |
| `stale` | older than 36 s (two full X/Y/E rounds) | no |
| `current` | read in this session, recently, last read succeeded | yes |

Every stop/start opens a new acquisition session (`current_session`). Earlier values stay as history but are not current again until a new read succeeds.

`motor_control.temperatures.<axis>` also has:
- `temperature`: `null` until the first read;
- `last_update` and `last_attempt` (reactor monotonic seconds);
- `last_error`, `read_errors` and `consecutive_errors`;
- `session`, the session of the last successful read.

Zero and negative readings are accepted as measurements. NaN, infinity and non-numeric answers count as failed reads.


## MOT2 protection answers

The protection query (`FUNC_PROTECTION` `0x0C`, data `11`) must answer with exactly 8 bytes: `error_code` then `warning_code`, each a little-endian uint32. `motor_map.json` types the matching firmware parameters (`protection_param_err_code_mask`, `protection_param_warning_code_mask` and the `*_backup` values) as `uint32_t`. No other data value or length is verified, so none is accepted. A firmware extension needs a documented format first; it is never padded or cut.

The bit meanings are in `ERROR_CODE_LABELS` and `WARNING_CODE_LABELS`. They match [Jacob's error explanation](https://jacob10383.github.io/k2-plus-custom-firmware/error-explanation/#motor-control); that page explains each bit and what to check.

The frame status byte carries latch bits: `0x01` stall, `0x02` error and `0x04` warning.

| Answer | Result |
| --- | --- |
| 8 bytes, latch bits consistent with the masks | decoded; `active`, `has_error`, `stalled` |
| a mask set without its latch bit | decoded as active; `status_mismatch: true` |
| error or warning latch bit set, matching mask 0 | unverified |
| unknown status bits | unverified |
| payload not 8 bytes | unverified |
| bad CRC, address or function | transport error; retried once by the client |

An unverified answer raises `ProtectionResponseError`, the same as a failed query:
- the cached fault stays;
- the axis is never reported healthy;
- the existing policies apply unchanged: X/Y shut down, E pauses and can be cleared, a stall-pin query that fails is handled as an unverified fault.

`motor_control.py` is bundled from Jacob's K2 firmware. On the next sync, keep `PROTECTION_PAYLOAD_FORMATS`, `ProtectionResponseError` and the strict `decode_protection_payload()`. The upstream version pads short payloads with zeros.

Hardware still to confirm: the real latch-bit behaviour after a clear, with the printer idle.

### Protection validity and clears

`motor_control.faults.<axis>.validity` says how far the cached protection data can be trusted. It is filled only by queries the controller already makes: the 60 s periodic poll, stall-pin queries, startup, homing recovery and the clear commands. `get_status` never sends a packet.

`state` is one of these, checked in this order:

| state | meaning |
| --- | --- |
| `clear_pending` | a clear was sent and no valid query has confirmed its outcome yet |
| `query_failed` | the last query of this axis failed (timeout, unverified answer) |
| `unknown` | no valid answer in this session; every motor startup or retry opens a new session |
| `stale` | the last valid answer is older than 129 s |
| `current` | a valid answer in this session, recent enough; `valid: true` only here |

129 s is two 60 s polls plus the worst case of one poll round: 3 axes × (1 s busy wait + 2 attempts × 1 s). One missed poll does not make the data stale; two do. The 36 s temperature threshold is not reused.

**Busy channel:** the protection poll and the motor temperature poll share the channel of each axis, and axis E's nozzle channel takes one request at a time. A poll that finds it busy waits up to 1 s for the other answer, then skips that axis for the round with one log line (`periodic protection poll skipped axis=e: channel busy`), without recording a failed query. The temperature poll reads a busy axis 0.1 s later. Before, the collision logged `transparent transport send already in progress` with a traceback, 2 to 5 times a day.

`validity` has these fields:
- `last_attempt`, `last_success`, `query_age` (reactor monotonic seconds);
- `last_error`, `total_errors`, `consecutive_errors`;
- `session` and `current_session`;
- `source` of the last valid answer (`query`, `periodic_poll`, `stall_pin:<n>`, `manual`, `clear-postcheck`, ...);
- `last_confirmed_fault`, kept as history after a clear: codes, time, session, source;
- `clear`: `requested_at`, `result`, `verified_at`, `unexpected_response`, `recheck_errors`, `last_recheck_error`.

**Clears:** the MOT2 clear command has no ACK. `clear_fault_latches()` therefore keeps the cached fault and marks the axis `clear_pending`. The next valid query sets `clear.result`:
- `confirmed`: the axis answered healthy;
- `persistent`: the fault is still there.

A failed or unverified recheck leaves it `pending` and counts in `recheck_errors`. A new startup session turns a pending clear into `abandoned`.

**Group queries:** axes are queried one at a time. If one axis fails, the axes that replied are still applied, and the error (`ProtectionQueryError`) carries both `partial` and `errors`. A single-axis query raises the original error.

A failed poll never shuts the printer down by itself. The policies on confirmed faults are unchanged.

## Motor parameters and telemetry (`MOTOR_PARAM_*`)

`motor_control` reads every parameter of the X, Y and E motor controllers and writes a short allow-list of X/Y tuning parameters to their RAM, inside host-side bounds. The reference for commands, the K2 Pro parameter table, status fields and error codes is [K2 Pro motor parameter API](K2_MOTOR_PARAM_API.md).

- The firmware checks no range, so the host does. Writes go to RAM only: this API never writes the motor flash, never resets it to factory values and never touches the protection settings.
- The table is chosen by the parameter version the motor reports (id 0): 583 is the firmware `mot2_002_071`, 587 is `mot2_002_081`, which the reference K2 Pro runs on X, Y and E (2026-12-20). Any other version (the K2 Plus `motor_map.json` data, for example) can be read but not written.
- Writes are refused while printing, paused, homing or with a motor fault, and wait for the toolhead to stand still. The first write to an axis after a Kalico start saves a full backup to `motor_params/` next to `printer.cfg`.
- A write re-initialises the motor controller, so X and Y lose their homed state: run `G28 X Y` afterwards (`motor_control.params.rehome_pending`).
- `MOTOR_PARAM_RESTORE` writes the boot values back: the `[motor_control]` override when configured, else the value in the motor's flash. A Kalico restart alone does not undo a RAM write; a power cycle does.
- Commands: `MOTOR_PARAM_GET`, `MOTOR_PARAM_DUMP`, `MOTOR_PARAM_SET`, `MOTOR_PARAM_RESTORE`, `MOTOR_TELEMETRY_START`, `MOTOR_TELEMETRY_STOP`.
- Status: `motor_control.params`, `motor_control.param_api` (the table with bounds), `motor_control.telemetry` (measured sample rate and round trip).
- Soft homing gains, off by default: `x_homing_spd_kp` and `y_homing_spd_kp` in `[motor_control]` give the speed-loop gain used during G28, so the normal gain can be stiffer than X homing tolerates. The normal value goes back after every homing, also a failed one, without losing the homed state. With it, `spd_kp` may go up to 0.08 on that axis. Details in [Soft gains while X/Y home](K2_MOTOR_PARAM_API.md#soft-gains-while-xy-home). Tested on the reference printer on 2026-12-20: 20 of 20 `G28 X Y` at `spd_kp` 0.06, 1.3 s longer each.

Reads, telemetry and RAM writes on X and Y ran on the reference printer on 2026-12-20. The start-up overrides and `MOTOR_FLASH_PARAM` are unchanged and keep working without these bounds.


## Probe baseline and Cartographer

PRTouch homes Z. The Cartographer uses the official [Cartographer3D plugin](https://github.com/Cartographer3D/cartographer3d-plugin) (see the [K2-OpenHost Cartographer guide](https://github.com/MzTechnology97/K2-OpenHost/blob/main/docs/en/CARTOGRAPHER.md)):

- `register_as_probe: False` is mixed mode: PRTouch stays the Z probe and the Cartographer scans the bed mesh. Verified on 2026-10-26. `klippy/extras/homing.py` asks for the scan model only when the Cartographer homes Z (`_scanner_homes_z`), and the `BED_MESH_CALIBRATE` wrapper in `macros/print.cfg` adds `PROBE=cartographer` so the mesh does not fall back to PRTouch.
- `register_as_probe: True` makes the Cartographer the only probe. Not verified yet.

### Axis twist compensation

Kalico's `[axis_twist_compensation]` keeps one map per probe (KalicoCrew/kalico #1055). `AXIS_TWIST_COMPENSATION_CALIBRATE PROBE=cartographer REFERENCE_PROBE=<nozzle probe>` measures a full mesh with both probes; it needs `mesh_min`, `mesh_max` and `probe_count` (3 or more per axis) in the section, and its layout is fixed.

`START_PRINT` calibrates before every print instead, because the X beam changes with the chamber temperature. That has to be short and over the print area, so `klippy/extras/axis_twist_line.py` adds two commands:

- `AXIS_TWIST_COMPENSATION_LINE PROBE=<target> REFERENCE_PROBE=<name> [AXIS=X|Y] [START=<mm>] [END=<mm>] [LINE=<mm>] [SAMPLE_COUNT=5] [<probe_parameter>=<value>]` measures one line with the target probe, then with the reference probe, through Kalico's own two-pass calibration. The result is the target's map, constant across the other axis and held at its end values outside the line. `START`, `END` and `LINE` default to `calibrate_start_x`, `calibrate_end_x` and `calibrate_y` (or the `_y`/`_x` ones for `AXIS=Y`). A failed pass restores the previous map. `SAVE_CONFIG` stores the map like a full one.
- `AXIS_TWIST_COMPENSATION_CLEAR [PROBE=<name>]` drops the active map of one probe, or of all. Saved maps come back at the next start.

`PRTOUCH_AXIS_TWIST_COMPENSATION` runs the line command for the Cartographer against the nozzle probe (`prtouch`, or `load_cell_probe` with the Kalico MCU firmware), with `home_samples` contacts per point. With the Cartographer as the only probe, `START_PRINT` uses `REFERENCE_PROBE=cartographer_touch`.

Line values saved by an older Kalico (`z_compensations`) are imported by Kalico for the default probe. When that probe is at the nozzle they are moved to the probe beside it, which they were measured for.

Hardware status: tested on the reference K2 Pro on 2026-12-21 (kalico #120): `PRTOUCH_AXIS_TWIST_COMPENSATION AXIS=X` with a cold nozzle, 5 points, 57-59 s per line, lines at Y=50, 150 and 250 within ±0.016 mm; a full `START_PRINT` with the hot twist line and a 40x40 Cartographer mesh printed normally. It runs before every print since.

### Hybrid mesh

One line cannot describe the whole error: on the reference printer the scan-to-nozzle difference along Y has the opposite slope at the left and the right of the bed, and it changes with the build plate.

`BED_MESH_TOUCH_CORRECT [PROBE=<nozzle probe>] [GRID_SPACING=70] [GRID_MAX=4] [<probe_parameter>=<value>]` (`klippy/extras/axis_twist_line.py`) runs after a Cartographer scan. It touches a coarse grid over the active mesh with the nozzle, 3 to `GRID_MAX` points per axis about `GRID_SPACING` mm apart and 10 mm inside the mesh edge, and adds the smoothly interpolated difference to the dense scan. Three more contacts at `zero_reference_position` set the zero of the corrected mesh, at the point where `PRTOUCH_HOME` homes Z. A contact more than 0.15 mm off the others is an error, and any failure keeps the scanned mesh.

The **Hybrid Mesh** switch of `macros/openhost_controls.cfg` makes `START_PRINT` use it in place of the twist line, in mixed mode only (Cartographer mesh, PRTouch as the nozzle probe). `variable_hybrid_mesh` in `_START_PRINT_VARS` is the default until the switch is saved.

Measured on the reference K2 Pro on 2026-12-29, bed at 60 °C, against 70 nozzle contacts over 250x245 mm: 0.013 to 0.014 mm rms (0.045 mm at the worst point) without correction, 0.0138 mm with the X line, 0.008 mm (0.020 mm at the worst point) after `BED_MESH_TOUCH_CORRECT`, in three runs. The 19 contacts take about 45 s.

The scan itself can be short: 40x20 points at `speed: 400` take 22 s instead of 65 s for 40x40 at 200 mm/s, and differ from it by 0.004 mm rms, against 0.003 mm between two identical 40x40 scans.

## Power-loss recovery on the K2 Pro

Upstream `power_loss_recovery.py` re-references Z through `[z_align]`: the MCU drops the bed onto the bottom photoelectric switch, away from the nozzle and the part, and the checkpoint stores where that switch sits in the print's Z coordinates. The K2 Pro has the same bottom switch with a single Z motor (Creality F012 stock: `endstop_pin_z: PA15`), so OpenHost enables `[z_align]` with the stock K2 Pro values and adapts `z_align.py` to accept a one-stepper reference frame.

`PLR_RECOVER CONFIRM=1` then follows the upstream flow: drop to the switch, home X/Y, rise to `max_print_z + recovery_lift` (capped by `maximum_recovery_z` and `zmax`) at the K2 Pro `max_z_velocity` of 10 mm/s, and restore heaters, CFS, mesh and position. Because `[z_align]` is configured, the first `G28` after boot also drops the bed to the switch before the fast rise and PRTouch homing, as on the stock firmware. State files default to `~/printer_data` on the CM5. `config/k2/printer.cfg` lists every option of Jacob's [config reference](https://jacob10383.github.io/k2-plus-custom-firmware/config-reference/) (`state_path`, `candidate_interval`, `checkpoint_interval`, `recovery_lift`, `maximum_recovery_z`, `recovery_travel_speed`, `recovery_z_speed`, `nozzle_standby`) plus OpenHost's `z_reference`, each with a comment. The K2 Pro values (`z_align`, `maximum_recovery_z: 295`, `recovery_z_speed: 10`) are the validated ones.

For single-Z printers without a bottom switch, `z_reference: trusted_position` restores the physical Z stored with each checkpoint instead; it is not used on the K2 Pro.

Integrated homing through `[z_align]` is hardware-validated (three consecutive `G28` / `M84` cycles aligned at the first MCU attempt on 2026-10-03). It requires the stock 16 Z microsteps: at 64 the MCU-driven routine lost steps and failed with photoelectric errors. `PLR_RECOVER` still needs a supervised power-cut validation.

## Kalico MCU firmware (experimental)

The main and nozzle MCUs can run Kalico's own firmware instead of Creality's, ported from Jacob10383's `native-mcu-beta` (K2 Plus). The images are built from this repository (`config/k2/firmware`) and flashed from the T113 with the installer helper. The host supports both firmwares; the stock one stays the default and is unchanged.

The host recognises Kalico's firmware by the `K2_MOTOR_LATCH_OPTIONAL_OID` constant both boards declare (`klippy/extras/k2_native.py`). From it, with no config change:

- `[z_align]` runs Kalico's MCU routine: a fast drop to the bottom switch, then two slow passes that each retract `retract_dist` and approach again. The two passes must agree within `repeat_tolerance` (default 0.01 mm); after the last retry up to `repeat_max` (0.5 mm) is accepted with a warning. `printer.z_align.firmware` and `last_repeat_mm` report it.
- The E motor tunnel uses USART3 (PB11/PB10) on the nozzle MCU, with a sequence number per command and a re-query of a lost reply instead of a resend.
- The motor address pins at startup become one `motor_address_latch` command around the RS-485 discovery, instead of host-driven GPIOs. The latch holds the G-Code mutex and waits for moves.
- The X/Y prime move of the first `G28` after a restart is skipped: the stock firmware needed it.

Selected by the config: `config/k2/macros/native_mcu.cfg` replaces `macros/prtouch.cfg` in `printer.cfg`. It sets `[lis2dw] firmware: kalico`, z_align speeds and distances in real bed mm (the stock values are in Creality step units), and Kalico's `[load_cell_probe]` (CS1237 at 1280 SPS, trigger force in grams, tap analysis, circle retries with a nozzle wipe). With a `[load_cell_probe]` section, `[prtouch]` loads `prtouch_native.py`: the same `PRTOUCH_*` commands on top of the load cell probe. The nozzle touch then stops Z through Klippy's trsync between the two MCUs, not the stock wire.

To go back to the stock firmware: flash it back with the helper and include `macros/prtouch.cfg` again.

Not ported: Jacob's generic MCU/serial changes. Hardware status (K2 Pro, 2026-12-19): flashed at 230400 and printing. Motor startup, `G28`, the E motor tunnel, the CFS, the Cartographer mesh and `SHAPER_CALIBRATE` (no accelerometer drops while the load cell streams) work. `PRTOUCH_HOME` spreads 0.5-2 µm between taps (stock: about 2.5 µm), and the X twist measured with the native load cell matches the stock one within 4 µm. Native z_align and `mcu-kalico restore` are not tested yet.

The z_offset moves when you switch firmware. The native probe finds the real contact point, while the stock prtouch triggered with the nozzle already pressing on the bed, and the old `[prtouch] z_offset` is no longer used. On our K2 Pro, `[load_cell_probe] z_offset: 0.040` (nozzle 0.04 mm lower) gave the same first layer as before with the slicer offsets unchanged. Start from there and check the first layer.

### Adaptive pressure advance (experimental)

Ported from Jacob10383's `native-mcu-beta`, in two parts.

**Measuring with the load cell (`[pa_tester]`).** `TEST_PRESSURE_ADVANCE` extrudes in place, with the nozzle hot and above the bed, stepping between a low flow and one or more higher flows. The nozzle load cell records how the pressure follows each step, and the command reports the pressure advance per flow, the fitted curve as a `SET_PRESSURE_ADVANCE` command, and the same result as an OrcaSlicer adaptive pressure advance model. It applies nothing; `PA_CALIBRATE` runs the same test and applies the result. It needs the Kalico MCU firmware, because only that firmware streams the load cell to the host, and `numpy` in Klipper's Python environment. The section is in `macros/native_mcu.cfg`, commented out.

**Pressure advance that follows the flow.** `SET_PRESSURE_ADVANCE ADVANCE=<k> FLOW_EXPONENT=<n> [MIN_FLOW=<flow>] [MAX_FLOW=<flow>]` sets `pressure_advance = k * flow^-n` instead of one value, applied in the extruder's step generation (`klippy/chelper/kin_extruder.c`). It works with either MCU firmware. `FLOW_EXPONENT=0` goes back to a single value.

With a curve active:

- a `SET_PRESSURE_ADVANCE ADVANCE=...` without `FLOW_EXPONENT`, as OrcaSlicer writes it, is reported and ignored;
- the CFS still sets a slot's own pressure advance when the slot is loaded (see [Pressure advance and maximum flow per filament](#pressure-advance-and-maximum-flow-per-filament)). That replaces the curve with the slot's single value, unless the slot's filament has adaptive pressure advance on (below);
- `START_PRINT` switches a curve left over from the previous print back to the single value. A filament with adaptive pressure advance on gets its curve again at the print's first tool change; otherwise set the curve after `START_PRINT` (for example in the filament start G-code).

Without `FLOW_EXPONENT` nothing changes in how pressure advance is set. The smoothing of pressure advance is computed differently from before (running sums over the moves in the smoothing window, for speed), for a single value too.

Hardware status: tested on the K2 Pro (December 2026) with SUNLU Matte PETG HS at 245 °C. `TEST_PRESSURE_ADVANCE FLOWS=4,8,12,16,20` measured 0.051-0.058 at 4-8 mm³/s down to 0.034-0.035 at 20 mm³/s, and two runs gave `ADVANCE=0.32`-`0.39 FLOW_EXPONENT=0.73`-`0.79 MIN_FLOW=10`. With several flows the per-flow values repeat within ±0.002; the default two-step test varied more between runs. The same four Voron cubes printed with the curve and with the slicer's single value 0.048 showed no visible difference on corners or walls. The curve matters more on parts whose flow changes a lot within a layer. The `[pa_tester]` flows in Jacob's branch (slow 6, high 30 mm³/s, purge 20 mm) are from a K2 Plus; on the K2 Pro `high_flow: 12` was used.

**Per filament, from the CFS library.** Off unless a filament's profile turns it on; nothing changes for the others. A custom library filament can carry two more fields:

- `adaptive_pa`: `true` turns it on for that filament;
- `pa_curve`: `{"advance": k, "flow_exponent": n, "min_flow": q0, "max_flow": q1}`, the values `SET_PRESSURE_ADVANCE` takes (`max_flow` optional, at least twice `min_flow`). Usually written by the calibration below.

Both are left out of the library file when unset, so existing files load and save as before. Read-only catalog filaments and manual slot profiles have no curve.

```text
_BOX_FILAMENT_SET ID=90002 MATERIAL=PETG ADAPTIVE_PA=1          # turn it on (0 turns it off)
_BOX_FILAMENT_SET ID=90002 MATERIAL=PETG PA_CURVE=0.36,0.76,10  # advance,flow_exponent,min_flow[,max_flow]; empty clears
_BOX_PA_CALIBRATE SLOT=0                                         # measure and save the loaded slot's curve
```

Mainsail K2-OpenHost does the same from the filament library: an on/off switch and the curve fields in the profile editor, and **Calibrate adaptive PA…** in a custom profile's menu.

When a slot is loaded and its filament has adaptive pressure advance on:

- **With a curve**, the box sets it (`SET_PRESSURE_ADVANCE ADVANCE=k FLOW_EXPONENT=n MIN_FLOW=q0 MAX_FLOW=q1`, keeping `smooth_time`; `MAX_FLOW` is 50 when the curve has none). This also applies when the print file enables pressure advance for that filament: the extruder ignores the slicer's `ADVANCE=` line while the curve is active. If the extruder refuses the curve, the slot's single value is used and the reason is reported.
- **Without a curve**, the slot gets its single value as before. Then:
  - while idle, Mainsail and HelixScreen show a prompt (`// action:prompt_*`) offering to calibrate. **Calibrate** runs `_BOX_PA_CALIBRATE`. **Not now** keeps the single value and stops asking for that filament until Klipper restarts;
  - during a print, including the first load after `START_PRINT`, there is no prompt, because it would hold up the print. The print uses the single value and the console says how to calibrate later.

`_BOX_PA_CALIBRATE SLOT=<n>` needs the slot loaded, the printer idle and `[pa_tester]`. It:

1. moves to the wastebin (`BOX_GO_TO_WASTEBIN`);
2. heats to the slot's print temperature (`M109`);
3. runs `TEST_PRESSURE_ADVANCE FLOWS=4,8,12,16,20`, leaving out flows above the filament's max flow (at least three must remain);
4. sets the nozzle back to the temperature it had before, even if the test fails;
5. saves the fitted curve in the filament's `pa_curve` and applies it.

If the test fits no curve, nothing is saved.

## Host fan (CM5)

The reference host is a Raspberry Pi **Compute Module 5** on a Waveshare **CM5-IO-BASE-A**. The board's 4-pin fan header is wired to the CM5's own `FAN_PWM` and `FAN_TACH` pins, not to an I2C fan controller like the EMC2301 of the CM4-IO-BASE-A. The kernel drives it through the `pwm-fan` driver: RP1 PWM channel 3, hwmon `pwmfan`, with the RPM taken from the RP1's tachometer counter. Out of the box it follows the trip points of the CPU thermal zone: off below 50 °C, then 75, 125, 175 and 250 of 255 at 50, 60, 67.5 and 75 °C.

`[host_fan]` (`klippy/extras/host_fan.py`, example `config/k2/macros/host_fan.cfg`) moves that control into Klipper:

- **How:** while Klipper drives the fan it sets the `mode` of the `cpu-thermal` zone to `disabled`, so the kernel stops changing the fan; it writes `pwm1` and reads `fan1_input`. CPU throttling at 85 °C is done by the firmware and is not affected.
- **Control:** `target` (default) keeps the fan at `min_speed` up to `target_temp`, then raises it linearly to `max_speed` at `target_temp + ramp_delta`. `manual` holds a fixed speed. `kernel` gives the fan back to the kernel and only monitors. Above `full_speed_temp` the fan runs at `max_speed` in every mode. A fan starting from a stop gets `kick_start_time` at full speed.
- **Hand-back:** on a Klipper disconnect (restart, `FIRMWARE_RESTART`, service stop) and on a shutdown (unless `shutdown_speed` is set) the zone goes back to `enabled`. If the Klipper process dies, the installer helper's `ExecStopPost` drop-in for `klipper.service` does the same.
- **Front ends:** the fan is published as `temperature_fan cm5_fan`. Mainsail and Fluidd show its temperature, target, speed and RPM, Moonraker records its history, and the target can be set from the temperature panel (`SET_TEMPERATURE_FAN_TARGET`).
- **Stall check:** while it drives the fan, `stall_time` seconds without tachometer pulses print a `!!` warning in the console.
- **Permissions:** Klipper needs group write access to the hwmon `pwm1` and to the zone's `mode`. The installer helper's `./helper.sh install host-fan` adds a udev rule for this, the `klipper.service` drop-in and the include. Without them, `[host_fan]` reports the reason and only monitors.

Commands: `SET_HOST_FAN TARGET=55`, `SET_HOST_FAN SPEED=0.6`, `SET_HOST_FAN MODE=kernel`, `HOST_FAN_STATUS`. Options are in the [Config Reference](Config_Reference.md#host_fan). Tests: `test/test_host_fan.py`.

## Local extras and clean Git updates

Moonraker/Mainsail update management expects this repository to remain clean. Files tracked by this fork should not be overwritten by external installers. Locally installed extras such as ShakeTune can remain outside Git tracking so they do not mark the Kalico repository dirty.

Fixes tested directly on the CM5 must be committed to this branch.

CI: the Build test workflow uses the upstream `dangerklippers/klipper-build` image, whose MCU data dictionaries follow upstream Kalico. It is pinned to a digest (`.github/workflows/ci-build_test.yaml`) since upstream changed `indx_set_control_params` on 2026-10-08; move the digest when this branch syncs with upstream. A modified tracked file blocks Moonraker updates, and a hard recovery from the update manager discards it.

The K2 extras, CFS stack included, are maintained here. They used to be mirrored to `MzTechnology97/k2-pro-custom-firmware:k2-openhost`, checked by a drift workflow. That repository is archived since 2026-10-04 as read-only history, and the mirror and its workflow are gone.

Upstream changes from Jacob10383 are reviewed directly against [Jacob10383/k2-plus-custom-firmware](https://github.com/Jacob10383/k2-plus-custom-firmware) (`extras/`) and [Jacob10383/kalico](https://github.com/Jacob10383/kalico), then ported here as before.

## Open tests

The open tests (two-colour print, pause with a slot change, power-loss recovery, Cartographer as the only probe, the RS-485 watchdog during a print) are listed in the [K2-OpenHost test status](https://github.com/MzTechnology97/K2-OpenHost/blob/main/docs/en/TEST_STATUS.md#open).


## Canonical project documentation

See `MzTechnology97/K2-OpenHost` for architecture, test status, roadmap, safety boundaries and complete cross-project credits.