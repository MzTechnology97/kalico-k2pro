# K2 Pro motor parameter API

`motor_control` gives bounded access to the parameters of the closed-loop MOT2 motor controllers (X, Y and E) and to the values they report, for tuning tools and for a look from the console or from Moonraker.

**Status of this document:** the API below is implemented and covered by unit tests with fake motors. The read side (dump and telemetry) ran on the reference K2 Pro on 2026-12-20; no write has been made on a printer yet. The last section lists what is implemented, what is not, and what waits for a hardware test.

## Rules

1. Every parameter the firmware has can be read, on X, Y and E.
2. Writes go to RAM only (`sys_param`, function `0x06`). This API never writes the motor flash, never sends the factory reset (`flash_param` sub-command 1) and never sends a protection sub-command other than the status query.
3. Writes go to X and Y only. E is read-only.
4. Only the parameters on the allow-list are written, and only inside the bounds of the table below. The firmware checks no range, so the host does.
5. A write is refused while a print is running or paused, during homing, while a motor fault is active, and while the motors are not ready. Then it waits for the queued moves to end and for 0.5 s, and checks again.
6. Before the first write to an axis after a Kalico start, the whole parameter set of that axis is read and saved to a backup file. If the backup cannot be saved, nothing is written.
7. A write clears the homed state of X and Y. `G28 X Y` is needed before the next move.

Why rule 7: a RAM write is followed by the apply command, which switches the power stage off and re-initialises the controller. The controller then takes its position reference from the encoder again, so the commanded position and the real one can differ by a fraction of a millimetre. This comes from the analysis of the firmware and is not measured yet.

## Firmware and parameter tables

`motor_map.json` in Kalico lists 227 parameter ids. That is K2 Plus data. The K2 Pro firmware `mot2_002_071` has 78 ids, and `mot2_002_081` the same less id 204.

The table is chosen by what each motor reports: its parameter version (id 0, `flash_param_version`) is read from RAM on the first command that needs it. Nothing is read at start-up for this.

| Parameter version | Firmware | Table | Writes |
| --- | --- | --- | --- |
| 583 | `mot2_002_071` | the 78 parameters below | X and Y, allow-list |
| 587 | `mot2_002_081` (the X, Y and E motors of the reference K2 Pro, read 2026-12-20) | the same, without id 204 | X and Y, allow-list |
| anything else (518 in `motor_map.json`) | not known to this API | the ids and names of `motor_map.json` | none: `unsupported_firmware` |

The 081 table is the 071 one: the two parameter registries, extracted from the firmware images, have the same ids, types and sizes apart from id 204, and the reference printer's motors answer exactly those ids with values that fit their names. A static analysis of 081 against 071 (2026-12-20) found the write path unchanged: a RAM write (`0x06`/1) disables the drive, stores the value without a range check, re-initialises the controller and re-enables the drive if no fault is latched; apply (`0x06`/3) is the same as in 071. The defaults, the control step and the protections are the same too. 081 adds read-only diagnostic commands `0x13` to `0x16` (a snapshot at a protection trip, and the last 10 task ticks of position and speed); this API does not use them. The first write on a printer is still the hardware test (see the last section).

So a K2 Plus keeps what it had: the same ids, readable under their `motor_map.json` names, and no write through this API. The start-up overrides of `[motor_control]` and the commands that existed before are unchanged on every printer.

### Parameters of `mot2_002_071` and `mot2_002_081`

Id 204 (`com_char_cmd_support`) exists in 071 only.

Names are the firmware's own, with `.` written as `_`. `PARAM=` also accepts the id, the `motor_map.json` key and the `[motor_control]` option name (`x_controller_pos_loop_pid_param_kp`).

The defaults are what the firmware loads when its flash is not valid: one set in the X/Y image and one in the E image. They are not what a given motor stores; that is the `flash` column of `MOTOR_PARAM_DUMP`. On the reference K2 Pro (2026-12-20) the flash of X, Y and E holds exactly these defaults, apart from the calibration (ids 9, 25) and the values the firmware derives (117, 125). So the tuned values below exist only in RAM, written by Kalico at every start. On the reference K2 Pro, `[motor_control]` overrides 15 of them at every start (`config/k2/macros/motor_control.cfg`): `pos_kp` 300, `spd_kp` 0.032, `spd_ki` 5.5, `cur_kp` 2.5, `cur_ki` 200, `leso_b0k` 1, `leso_z3k` 0, `leso_wp` 4000, `leso_ws` 4000, `leso_wd` 400, `iaib_filter_en` 1, `iaib_filter_fc` 8000, tracking error 0.3 rad for 0.1 s, `step_subdivision` 32, the same on X and Y.

The bounds are host-side, for X and Y, narrow around the values in use. They are not limits of the firmware.

| id | name | type | unit | default X/Y | default E | bounds X/Y | level | `motor_map.json` key |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | `flash_param_version` | uint16_t |  | 583 | 583 |  | read-only | `param_flash_param_version` |
| 1 | `boot_key` | uint16_t |  | 17030 | 17030 |  | read-only | `param_boot_key` |
| 2 | `flash_key_write_retries_num` | uint16_t |  | 5 | 5 |  | read-only | `param_flash_key_write_retries_num` |
| 3 | `system_startup_delay_ms` | uint16_t | ms | 100 | 100 |  | read-only | `param_system_startup_delay_ms` |
| 4 | `pwm_period_s` | float | s | 3.5e-05 | 3.5e-05 |  | read-only | `param_pwm_period_s` |
| 5 | `task_period_s` | float | s | 0.00014 | 0.00014 |  | read-only | `param_task_period_s` |
| 6 | `use_default_param` | uint16_t |  | 0 | 0 |  | read-only | `param_use_default_param` |
| 7 | `singleturn_control_mode` | uint16_t |  | 1 | 1 |  | read-only | `param_singleturn_control_mode` |
| 8 | `elec_angle_calibration_standar_deg` | float | deg | 15 | 15 |  | read-only | `param_elec_angle_calibration_standar_deg` |
| 9 | `elec_offset` | float | deg | 0 | 0 |  | read-only | `param_elec_offset` |
| 10 | `phase_order_invert` | int16_t |  | 0 | 1 |  | read-only | `param_phase_order_invert` |
| 11 | `emergency_pin_mode` | uint16_t |  | 1 | 1 |  | read-only | `param_emergency_pin_mode` |
| 12 | `stall_mode` | uint16_t |  | 2 | 2 |  | read-only | `param_stall_mode` |
| 13 | `stall_cur_A` | float | A | 0.7 | 0.7 |  | read-only | `param_stall_cur_A` |
| 14 | `stall_pos_err_rad` | float | rad | 0.012 | 0.015 |  | read-only | `param_stall_pos_err_rad` |
| 20 | `ud_cal_set` | float | x24V | 0.15 | 0.06 |  | read-only | `param_ud_cal_set` |
| 21 | `motion_dir` | float |  | 1 | 1 |  | read-only | `param_motion_dir` |
| 23 | `encoder_calibtate_official_ud_cal_set` | float | x24V | 0.15 | 0.06 |  | read-only | `param_encoder_calibtate_official_ud_cal_set` |
| 25 | `elec_offset_err_deg` | float | deg | 0 | 0 |  | read-only | `param_elec_offset_err_deg` |
| 26 | `driver_board_power_supply_V` | float | V | 24 | 24 |  | read-only | `driver_board_param_power_supply_V` |
| 28 | `driver_board_amp_gain` | float | V/V | 20 | 20 |  | read-only | `driver_board_param_amp_gain` |
| 30 | `driver_board_R_of_current_sample_ohm` | float | ohm | 0.05 | 0.02 |  | read-only | `driver_board_param_R_of_current_sample_ohm` |
| 41 | `motor_R` | float | ohm | 0.78 | 2 |  | read-only | `motor_param_R` |
| 42 | `motor_L` | float | H | 0.0014 | 0.0012 |  | read-only | `motor_param_L` |
| 43 | `motor_Ke` | float | V*s/rad | 0.0986761 | 0.0463 |  | read-only | `motor_param_Ke` |
| 63 | `mcu_input_pulse_counter_trigger_mode` | uint16_t |  | 1 | 1 |  | read-only | `mcu_param_input_pulse_counter_trigger_mode` |
| 64 | `mcu_input_pulse_counter_filter_level` | uint16_t |  | 4 | 4 |  | read-only | `mcu_param_input_pulse_counter_filter_level` |
| 66 | `en_ffd_idiq` | uint16_t |  | 1 | 1 |  | read-only | `controller_param_en_feedforward_idiq` |
| 67 | `en_ffd_uduq` | uint16_t |  | 1 | 1 |  | read-only | `controller_param_en_feedforward_uduq` |
| 70 | `pos_kp` | float | 1/s | 300 | 150 | 150 … 450 | standard | `controller_pos_loop_pid_param_kp` |
| 86 | `spd_kp` | float | A*s/rad | 0.028 | 0.15 | 0.015 … 0.06, 0.08 with soft homing gains | standard | `controller_spd_loop_pid_param_kp` |
| 87 | `spd_ki` | float | A/rad | 6 | 35 | 2 … 12 | standard | `controller_spd_loop_pid_param_ki` |
| 89 | `spd_kc` | float |  | 0.5 | 0.3 |  | read-only | `controller_spd_loop_pid_param_kc` |
| 94 | `spd_fal_en` | uint16_t |  | 0 | 1 |  | read-only | `controller_spd_loop_pid_fal_param_en` |
| 95 | `spd_fal_a` | float |  | 1 | 0.8 |  | read-only | `controller_spd_loop_pid_fal_param_a` |
| 97 | `spd_fal_zoom` | float |  | 0.1 | 0.1 |  | read-only | `controller_spd_loop_pid_fal_param_zoom` |
| 102 | `cur_kp` | float | x24V/A | 2.5 | 0.6 | 1.75 … 4.0 | expert | `controller_cur_loop_pid_param_kp` |
| 103 | `cur_ki` | float | x24V/(A*s) | 200 | 200 | 140 … 260 | expert | `controller_cur_loop_pid_param_ki` |
| 105 | `cur_kc` | float |  | 0.5 | 0.3 |  | read-only | `controller_cur_loop_pid_param_kc` |
| 110 | `cur_fal_en` | uint16_t |  | 0 | 0 |  | read-only | `controller_cur_loop_pid_fal_param_en` |
| 111 | `cur_fal_a` | float |  | 1.3 | 1.2 |  | read-only | `controller_cur_loop_pid_fal_param_a` |
| 113 | `cur_fal_zoom` | float |  | 0.25 | 0.25 |  | read-only | `controller_cur_loop_pid_fal_param_zoom` |
| 116 | `leso_b0k` | float |  | 1 | 1 | 0.5 … 2 | standard | `controller_leso_param_b0k` |
| 117 | `leso_b0` | float | rad/s^2/A | 0 | 0 |  | read-only | `controller_leso_param_b0` |
| 118 | `leso_z3k` | float |  | 0 | 0 | 0 … 1 | experimental | `controller_leso_param_z3k` |
| 119 | `leso_wp` | float | rad/s | 4000 | 4000 | 2000 … 10000 | experimental | `controller_leso_param_wp` |
| 120 | `leso_ws` | float | rad/s | 4000 | 4000 | 2000 … 10000 | experimental | `controller_leso_param_ws` |
| 121 | `leso_wd` | float | rad/s | 400 | 400 | 200 … 600 | experimental | `controller_leso_param_wd` |
| 122 | `fwc_en` | uint16_t |  | 1 | 0 | 0 … 1 | experimental | `controller_fwc_param_en` |
| 123 | `fwc_I_max` | float | A | 5.5 | 2.5 | 2 … 5.5 | experimental | `controller_fwc_param_I_max` |
| 125 | `fwc_phi_e` | float |  | 0 | 0 |  | read-only | `controller_fwc_param_phi_e` |
| 127 | `fwc_wm_base` | float | rad/s | 120 | 100 | 80 … 160 | experimental | `controller_fwc_param_wm_base` |
| 128 | `iaib_filter_en` | uint16_t |  | 0 | 1 | 0 … 1 | standard | `controller_cur_filter_param_en` |
| 130 | `iaib_filter_fc` | float | Hz | 6000 | 6000 | 3000 … 10000 | standard | `controller_cur_filter_param_fc` |
| 168 | `flashmg_checksum_restore_en` | uint16_t |  | ? | ? |  | read-only | `flash_manager_param_checksum_restore_en` |
| 173 | `protect_en` | uint16_t |  | 1 | 1 |  | read-only | `protection_param_protect_en` |
| 179 | `protect_peak_overcurrent_A` | float | A | 999 | 999 |  | read-only | `protection_param_prt_peak_cur_A` |
| 180 | `protect_continuous_overcurrent_A` | float | A | 4 | 2.5 |  | read-only | `protection_param_prt_continuous_cur_A` |
| 181 | `protect_continuous_overcurrent_time_s` | float | s | 1 | 6 |  | read-only | `protection_param_prt_continuous_time_s` |
| 182 | `protect_speed_over_limit_rad_s` | float | rad/s | 314.159 | 104.72 |  | read-only | `protection_param_prt_over_speed_rad_s` |
| 183 | `protect_speed_over_limit_time_s` | float | s | 0.1 | 0.1 |  | read-only | `protection_param_prt_over_speed_time_s` |
| 187 | `protect_pos_tracking_error_maximum_rad` | float | rad | 0.3 | 999 | 0.2 … 0.6 | standard | `protection_param_prt_track_max_err` |
| 188 | `protect_pos_tracking_error_time_s` | float | s | 0.01 | 1 | 0.01 … 0.3 | standard | `protection_param_prt_track_err_time` |
| 189 | `protect_power_voltage_min` | float | V | 20 | 20 |  | read-only | `protection_param_power_voltage_min` |
| 190 | `protect_mcu_temp_max` | float | degC | 115 | 115 |  | read-only | `protection_param_mcu_temp_max` |
| 191 | `protect_err_code_backup` | uint32_t |  | 0 | 0 |  | read-only | `protection_err_code_backup` |
| 192 | `protect_warning_code_backup` | uint32_t |  | 0 | 0 |  | read-only | `protection_warning_code_backup` |
| 200 | `step_subdivision` | uint16_t |  | 16 | 16 |  | read-only | `step_controller_param_subdivision` |
| 204 | `com_char_cmd_support` | uint16_t |  | 1 | 1 |  | read-only | `cmd_int_param_char_cmd_support` |
| 217 | `zazen_en` | uint16_t |  | 1 | 1 | 0 … 1 | standard | `zazen_param_zazen_en` |
| 218 | `zazen_trigger_time_s` | float | s | 1 | 1 | 0.2 … 5 | standard | `zazen_param_zazen_trigger_time_s` |
| 220 | `zazen_gain_spd_kp` | float |  | 0.7 | 0.5 | 0.3 … 1 | standard | `zazen_param_zazen_gain_spd_kp` |
| 221 | `zazen_gain_spd_ki` | float |  | 1 | 0.5 | 0.3 … 1 | standard | `zazen_param_zazen_gain_spd_ki` |
| 222 | `zazen_gain_cur_kp` | float |  | 1 | 1 | 0.3 … 1 | standard | `zazen_param_zazen_gain_cur_kp` |
| 223 | `zazen_gain_cur_ki` | float |  | 1 | 1 | 0.3 … 1 | standard | `zazen_param_zazen_gain_cur_ki` |
| 224 | `flash_key` | uint16_t |  | 23333 | 23333 |  | read-only | `param_flash_key` |
| 225 | `flash_checksum` | uint16_t |  | ? | ? |  | read-only | `param_flash_checksum` |
| 227 | `protect_continuous_overcurrent_clear_time_s` | float | s | 0.5 | 0.5 |  | read-only | (none) |

Levels:

- `standard`: written with `MOTOR_PARAM_SET` as it is.
- `experimental` and `expert`: need `EXPERIMENTAL=1`. `experimental` are levers nobody has explored on this printer (disturbance observer, field weakening). `expert` is the current loop: a wrong value gives noise, heat or instability.

Everything without bounds is read-only here. That includes the motor data (`motor_R`, `motor_L`, `motor_Ke`), the current measurement scale (ids 26, 28, 30), the stall settings (Kalico drives them itself), every protection limit except the tracking error, the anti-windup and FAL terms, and `step_subdivision`, which must change together with Klipper's `microsteps` and a restart.

### The current limit

`fwc_I_max` (id 123, 5.5 A on X/Y) is the only current limit the bus reaches, so it is writable, between 2.0 A and the stock 5.5 A, with `EXPERIMENTAL=1`.

It is not a general "run current". In this firmware it acts in field weakening only: above `fwc_wm_base` (120 rad/s, about 760 mm/s per motor) with `fwc_en` 1. Below that speed the current is limited by the output limit of the speed loop and by the clamp of the current reference, both 5.5 A, and both are constants in the firmware code that no command changes. Lowering the real limit at normal speeds needs a firmware patch.

`protect_continuous_overcurrent_A` (id 180, 4 A for 1 s) is a trip threshold, not a limit, and stays read-only.

## Commands

All answers go to the console. Errors start with the command name and a code from the table in "Errors", for example `MOTOR_PARAM_SET: out_of_bounds: pos_kp=500.0 is outside 150..450`.

### `MOTOR_PARAM_GET AXIS=<X|Y|E> PARAM=<name|id>`

Reads one parameter from RAM (`06/02`) and from flash (`07/06`) and prints both, with the bounds when it is writable. Two requests. It is allowed at any time; reads do not disturb the motor.

### `MOTOR_PARAM_DUMP [AXIS=XYE] [FLASH=1] [SAVE=0]`

Reads every parameter of the axes into the status cache and prints them. `FLASH=0` skips the flash read. `SAVE=1` also writes a backup file and prints its path.

- 77 or 78 parameters, two reads each: about 156 requests per axis. On the reference printer a dump of X, Y and E with the 227 `motor_map.json` ids (1362 requests) took 7.8 s.
- Refused while printing or paused (`busy`): it holds the G-code queue for the time of those requests.
- An axis that fails three reads in a row stops the dump with `read_failed`.

### `MOTOR_PARAM_SET AXIS=<X|Y|XY> PARAM=<name|id> VALUE=<number> [EXPERIMENTAL=1]`

Writes one allow-listed parameter to RAM. In order:

1. the axis, the table, the allow-list, the level and the bounds are checked; then the state (rule 5);
2. on the first write to the axis since Kalico started: a full dump of that axis (RAM and flash) is saved as a backup;
3. the queued moves end (`toolhead.wait_moves()`), 0.5 s pass, the state is checked again and the toolhead must have nothing queued;
4. write (`06/01`), apply (`06/03`), read back (`06/02`). A value that does not read back is `verify_failed`;
5. X and Y lose their homed state;
6. the protection state of the written axes is queried. An active fault is `motor_fault`.

With `AXIS=XY` the same value goes to X, then to Y.

### `MOTOR_PARAM_RESTORE [AXIS=XY]`

Reads every writable parameter and writes back the ones that differ from their boot value, under the same rules as `MOTOR_PARAM_SET`. When nothing differs it writes nothing and the axes stay homed.

The boot value of a parameter is what the axis holds after a power cycle and a Kalico start: the `[motor_control]` override when there is one, otherwise the value in the motor's flash. It is read from the motor and from the configuration each time, not from the backup file, so the command also works after a Kalico restart.

A boot value outside the bounds is reported as skipped and never written.

### Start-up overrides, restarts and making a value permanent

- A Kalico restart keeps the motors powered. The start-up writes the `[motor_control]` overrides that differ from what the motor holds, so a parameter with an override goes back to its configured value, and a parameter without an override keeps the value written at run time. A power cycle reloads everything from the motor flash, then the overrides.
- A run-time value that differs from its override changes nothing in `motor_control.readiness`: the override check (`override_policy`) runs at start-up only, when the value is written back anyway. `motor_ready` stays true and homing is not blocked. `MOTOR_CFG_OVERRIDE_STATUS` shows the difference as a mismatch.
- To keep a tuned value, put it in `[motor_control]` as `<axis>_<motor_map.json key>: <value>` (for example `x_controller_pos_loop_pid_param_kp: 280`) and restart. That is the existing start-up path, without bounds; the value lands in RAM at every start. Nothing here writes the motor flash, and `SAVE_CONFIG` does not cover `[motor_control]`.

### Soft gains while X/Y home

A stiffer speed loop moves better but makes X homing fail: the stall detector, which the K2 Pro uses as the X/Y endstop, fires early. Measured on the reference printer (2026-12-20): stall events per X homing rise from 3 at `spd_kp` 0.032 to 5.5 at 0.05 and 7.5 at 0.055, and at 0.06 X homing fails with "No trigger on x after full movement". Soft homing gains split the two: one value while homing, another for everything else.

```ini
[motor_control]
x_controller_spd_loop_pid_param_kp: 0.06
x_homing_spd_kp: 0.032
y_controller_spd_loop_pid_param_kp: 0.06
y_homing_spd_kp: 0.032
```

- `<axis>_homing_spd_kp` (X and Y, 0.015 … 0.06) is off when absent; without it start-up and homing are unchanged. It needs the start-up override of the same parameter on that axis, or Kalico does not start: if Kalico stops with the soft value in a motor, the next start writes the override over it.
- Every G28 session that homes X or Y (`G28`, `G28 X Y`, also inside `START_PRINT`) writes the soft values to RAM before it puts the X/Y motors in homing stall mode, and writes back the values RAM held before, after it puts the stall mode back. That is the value from `MOTOR_PARAM_SET` if one was set, else the start-up value. The same happens when the homing fails or aborts.
- These two writes keep the homed state. The restore after homing re-seeds the position reference: on the reference printer it moved both motors by 0.001 rad, about 0.006 mm of belt, in the same direction on every G28 (2026-12-20). That is well under the homing repeatability, and the next G28 starts from the endstops again. A session that homes Z only, as when `START_PRINT` homes Z with X and Y already homed, writes nothing to the X/Y motors; in a full `G28` the Z homing runs with the soft values.
- If the soft values cannot be written, the homing is refused and what was written is put back. If the values cannot be put back (a motor fault, no answer), X and Y lose their homed state, the console shows an error, and `motor_control.params.homing_gains` keeps the values to restore: the next G28 retries.
- With the option on an axis, `MOTOR_PARAM_SET` accepts `spd_kp` up to 0.08 on that axis.
- Cost: each of the two steps waits for the queued moves to end, then 0.5 s, then a read, a write, an apply and a read-back per motor, and one protection query. `G28 X Y` took 5.23 s instead of 3.96 s on the reference printer, 1.3 s more.

Tested on the reference K2 Pro (2026-12-20), X/Y only, with `spd_kp` 0.06 and `x/y_homing_spd_kp` 0.032: 20 of 20 `G28 X Y` homed, no fault, `spd_kp` read back 0.06 on both motors after every one, `homed_axes` stayed `xy`, nothing left to restore. At 0.06 without this option X homing failed. Distance between the two endstop triggers of one homing: X 0.06 to 0.09 mm, Y 0.09 to 0.13 mm. Not tested: a homing that fails or aborts with the option on, a full `START_PRINT`.

### How long a write blocks

`MOTOR_PARAM_SET` holds the G-code queue for: the end of the queued moves, then 0.5 s, then three requests (write, apply, read-back) and one protection query per axis, a few milliseconds each on RS-485. The first write to an axis after a start adds the backup dump, 156 requests. Not timed on a printer yet.

### `MOTOR_TELEMETRY_START AXIS=<X|Y|E|XY|…> [SIGNALS=all] [DURATION=10] [RATE=100]`

Starts sampling and returns at once; moves and other commands run while it samples.

- `SIGNALS`: comma-separated names from the table below, or `all`.
- `DURATION`: seconds, 0.1 to 600. Sampling ends by itself.
- `RATE`: requests per second in total, 1 to 1000. It is shared by all axes and signals, which are asked in turn.

Refused while printing or paused, and stopped (`aborted`) if a print starts.

### `MOTOR_TELEMETRY_STOP [NAME=<suffix>]`

Stops sampling, writes the samples to `/tmp/motor_telemetry-<suffix>.csv` (default suffix: date and time) and prints the count, the measured rate and the round-trip time. It also writes the file of a run that already ended by itself.

CSV columns: `time` (host monotonic seconds at the middle of the exchange), `print_time` (the main MCU's print time at that moment), `rtt` (round trip, seconds), `axis`, `signal`, `value`.

### Telemetry signals

One value per request (function `0x08`). The answer is four raw bytes.

| Signal | Index | Type | Unit |
| --- | --- | --- | --- |
| `pos_ref` / `pos_fdb` | 1 / 5 | float | rad, modulo 2π |
| `spd_ref` / `spd_fdb` | 2 / 6 | float | rad/s |
| `id_ref` / `id_fdb` | 3 / 7 | float | A |
| `iq_ref` / `iq_fdb` | 4 / 8 | float | A |
| `phase_current_a`, `phase_current_b` | 9, 10 | float | A |
| `stall_detected` | 14 | integer | flag |
| `encoder_single_turn`, `encoder_multi_turn` | 15, 16 | integer | counts |
| `mcu_temperature` | 17 | float | °C |
| `supply_voltage` | 18 | float | V |

Indices 11 to 13 are not analysed and 19 and above return the previous answer, so they are never requested. The indices come from the analysis of 071. On the reference printer (081, 2026-12-20, steppers off after a Kalico restart) 17 and 18 gave plausible, changing values (53-56 °C, 24.1-24.5 V), and so did the phase currents 9 and 10, in steps of 0.806 mA (3.3 V / 4096 at 1 V/A on X/Y). Every controller variable (1 to 8, 15, 16) stayed at one constant value for 6 s: with the drives off the control loop does not update them. Sample with the steppers enabled. During X/Y moves (same day, up to 300 mm/s) all of them followed the motion: `spd_fdb` peaked at 47.5 rad/s on a pure X move and 67 rad/s on a diagonal, which is what CoreXY gives at 300 mm/s with a 40 mm rotation distance, and `iq_fdb` peaked at about 0.3 A.

### Rate

The rate is set by the time one request takes, and the status reports it as measured (`rate_hz`, `rtt_ms`), whatever `RATE` asked for.

What is measured on the reference printer:

| Path | Round trip | Source |
| --- | --- | --- |
| GET on X, Y (RS-485) | median 1.55 ms, 99th percentile 4.6-5.0 ms, max 17 ms | `MOTOR_TELEMETRY_START ... RATE=1000`, 5 s, 2026-12-20 |
| GET on E (nozzle tunnel) | median 4.0 ms, 99th percentile 8.9 ms, max 16 ms | same |

Rates reached with `RATE=1000`, four signals, printer idle, no errors, the RS-485 link stayed `ok`:

| `AXIS` | samples per second in total |
| --- | --- |
| X | 577 |
| X and Y | 593 |
| E | 219 |
| X, Y and E, all 15 signals | 373 |
| X and Y during moves, six signals | 400 |

Ask for 500 at most on X/Y and 200 on E; more only queues.

Limits that follow from polling:

- The total is shared. Four signals on two axes at 500 requests per second are about 60 samples per second each.
- Two signals are never read at the same instant, so `pos_ref - pos_fdb` is not the tracking error while the axis moves. Polling suits steady quantities: `iq` at constant acceleration or speed, speed ripple, supply voltage, temperature, and statistics before and after a change.
- The firmware has no streaming.
- The CFS shares the RS-485 bus. Sampling runs outside prints only, and its requests queue with the CFS traffic.
- A request that times out counts for the RS-485 link watchdog like any other. Sampling stops by itself after five failed requests in a row (`failed`).

## Status

Read with Moonraker: `GET /printer/objects/query?motor_control=params,param_api,telemetry`. Nothing here sends a packet.

### `motor_control.params`

| Field | Content |
| --- | --- |
| `write_blockers` | why a write would be refused now; empty when allowed. Values: `shutdown`, `motor_not_ready`, `printing`, `paused`, `homing`, `motor_fault`, `cut_check` |
| `rehome_pending` | true from a write until X and Y are homed again |
| `homing_gains` | `config`: the soft values by axis; `saved`: the values to put back after the current or a failed homing; `last_error` |
| `writes` | the last 20 writes: `axis`, `name`, `id`, `from`, `to`, `readback`, `verified`, `source` (`set`, `restore`, `homing_soft` or `homing_restore`), `at` (host monotonic seconds), `wall` (Unix time) |
| `axes.<x\|y\|e>` | per axis, below |

Per axis:

| Field | Content |
| --- | --- |
| `param_version` | what the axis reported for id 0; `null` until the first command that reads it |
| `firmware` | `mot2_002_071`, or `null` for a version without a table |
| `writable` | true for X and Y on a firmware with a table |
| `read_at` | host monotonic seconds of the last full dump, or `null` |
| `values` | `name: value` read from RAM (the current values) |
| `flash` | `name: value` read from flash |
| `boot` | `name: value` for the writable parameters: the override, else the flash value; `null` while the flash value is not read |
| `changed` | the writable parameters whose RAM value differs from the boot value: `name: {boot, value}` |
| `errors` | `name: text` for the reads that failed in the last dump |
| `backup_file` | the backup saved for this axis since Kalico started, or `null` |

`values` and `flash` hold what the commands have read: everything after `MOTOR_PARAM_DUMP`, single entries after `MOTOR_PARAM_GET`, a write or a restore. They are empty after a Kalico start. A tool should run `MOTOR_PARAM_DUMP` once before it relies on them.

### `motor_control.param_api`

Static description, for tools that build their interface from it. It is the authority for names and bounds: if this document and the status differ, the status is right.

| Field | Content |
| --- | --- |
| `version` | `1` |
| `write_axes` | `["x", "y"]` |
| `write_settle` | seconds waited after the moves end, `0.5` |
| `tables.<firmware>` | `param_version` and `params.<name>`: `id`, `key` (the `motor_map.json` name, or `null`), `type`, `unit`, `default` (`xy`, `e`), `writable`, `min`, `max`, `level` |
| `telemetry_signals.<name>` | `index`, `unit`, `type` (`float` or `int`) |

### `motor_control.telemetry`

| Field | Content |
| --- | --- |
| `state` | `idle`, `running`, `done` (duration reached), `stopped` (by the command), `aborted` (print started, motors not ready, shutdown), `failed` (five errors in a row), `full` (100000 samples) |
| `plan` | what is sampled, in order: `["x:iq_fdb", "y:iq_fdb"]` |
| `duration`, `requested_rate` | as asked |
| `samples`, `errors`, `busy` | counts; `busy` are the times the E tunnel was in use by another query |
| `elapsed`, `rate_hz` | seconds sampled and samples per second, measured |
| `rtt_ms` | `min`, `avg`, `max` of the round trip, or `null` without samples |
| `last` | the newest value: `axis: {signal: value}` |
| `last_error`, `file` | the last error text; the CSV path once written |

## Backup files

`<configuration directory>/motor_params/motor_params-<YYYYmmdd-HHMMSS>-<axes>.json`, next to `printer.cfg`, so Moonraker's file manager shows them.

```json
{
 "created": "2026-12-19T15:04:05+0100",
 "reason": "before_first_write",
 "axes": {
  "x": {
   "addr": 129,
   "param_version": 583,
   "firmware": "mot2_002_071",
   "params": [
    {"id": 70, "name": "pos_kp", "key": "controller_pos_loop_pid_param_kp",
     "type": "float", "ram": 300.0, "flash": 300.0, "boot": 300.0, "error": null}
   ]
  }
 }
}
```

`reason` is `before_first_write` or `dump` (`MOTOR_PARAM_DUMP SAVE=1`). The file is a record. Nothing reads it back: `MOTOR_PARAM_RESTORE` takes the boot values from the motor and the configuration.

## Errors

A refused or failed request raises `MotorParamError`; its text is `<code>: <explanation>`.

| Code | Meaning |
| --- | --- |
| `axis_read_only` | a write to E |
| `unsupported_firmware` | the axis reports a parameter version without a table: no writes |
| `unknown_param` | the firmware of that axis has no such parameter, or `PARAM` is missing |
| `not_writable` | the parameter is not on the allow-list |
| `needs_experimental` | the parameter needs `EXPERIMENTAL=1` |
| `bad_value` | `VALUE` is missing, not a finite number, or not an integer for an integer parameter |
| `out_of_bounds` | the value is outside the bounds |
| `busy` | the state does not allow it; the text names the reasons (`printing`, `paused`, `homing`, `motor_fault`, `cut_check`, `motor_not_ready`, `shutdown`, `toolhead is moving`), or telemetry is already running |
| `motor_not_ready` | telemetry asked while the motors are not ready |
| `read_failed` | the axis did not answer: its version, a dump, or the value a restore needs |
| `backup_failed` | the backup file could not be written; nothing was written to the motor |
| `verify_failed` | written, but the value read back differs or a step failed. X and Y are un-homed all the same |
| `fault_query_failed` | written, but the protection state could not be read afterwards |
| `motor_fault` | written, and the motor reports a fault or warning afterwards |
| `unknown_signal` | a telemetry signal that is not in the table |
| `bad_axis` | `MOTOR_PARAM_GET` with more than one axis |

An `AXIS` value other than X, Y and E is refused by the existing axis parser with its own text (`unsupported AXIS=...`), without a code.

## From Python

A Kalico extra or plugin can call the same code without G-code:

```python
motor = printer.lookup_object("motor_control")
motor.param_dump(("x", "y"), flash=True, save=False)   # fills the status cache
motor.param_set(("x",), "pos_kp", 280.0)               # MotorParamError on refusal
motor.param_restore(("x", "y"))
motor.telemetry.start(("x",), ["iq_fdb", "spd_fdb"], duration=5.0, rate=200.0)
samples = motor.telemetry.stop()   # [(time, print_time, rtt, axis, signal, value)]
motor.telemetry.get_status()       # rate_hz, rtt_ms, ...
```

`param_set` and `param_restore` return `{"writes": [...], "rehome_required": bool}` (`param_restore` adds `skipped`). They wait for the moves to end, so they must run inside a G-code command, not from a timer. After either, home X and Y before moving. `except motor_control.MotorParamError as e: e.code` gives the code.

## Where the analysis and the code differ

The parameter table comes from a static analysis of the firmware image. Where it and Kalico disagree, this is what the code does today:

- Kalico does not read or log the motor firmware version, and does not use the version command (`0x0F`). The table is chosen by parameter id 0 instead.
- The analysis assumed the printer runs 071 (parameter version 583, read in October 2026). On 2026-12-20 all three motors reported 587, the 081 layout. When they changed is not known.
- `motor_map.json` has the K2 Plus ids. It lacks id 227 (`protect_continuous_overcurrent_clear_time_s`), which exists in 071 and 081. Id 227 is read through this API and is not writable.
- The analysis proposes 0.05 s as the lower bound of the tracking error time. The firmware default is 0.01 s, so the bound is 0.01 s: a motor on its default must stay restorable.
- The start-up overrides of `[motor_control]` are written without bounds, as before. This change does not touch them.
- `MOTOR_FLASH_PARAM` and `MOTOR_READ_PARAM`, the older debug commands, are unchanged. `MOTOR_FLASH_PARAM` writes any parameter of `motor_map.json` without bounds and writes the flash with `COMMIT=1`. They are not part of this API; tuning tools must not use them. On 081 the single-parameter flash write (`0x07`/5) only changes RAM, but `COMMIT=1` also sends save-all (`0x07`/3), which stores every value in RAM, start-up overrides included.

## Implemented, not implemented, not tested

**Implemented, unit-tested with fake motors:**

- the `mot2_002_071` and `mot2_002_081` tables and their selection by parameter version; the read-only fallback to `motor_map.json`;
- `MOTOR_PARAM_GET`, `MOTOR_PARAM_DUMP`, `MOTOR_PARAM_SET`, `MOTOR_PARAM_RESTORE`;
- the allow-list, the levels and the bounds, also for restore;
- the refusals of rule 5, the wait for standstill, the backup before the first write;
- the loss of the homed state after a write and `rehome_pending`;
- soft homing gains: apply and restore around the homing stall mode, restore after a failed homing, refusal and restore when the soft write fails, report and retry when the restore fails;
- `MOTOR_TELEMETRY_START` / `MOTOR_TELEMETRY_STOP`, the CSV, the measured rate;
- the status fields `params`, `param_api`, `telemetry`.

**Not implemented:**

- writes to E, and writes on any firmware other than 071 and 081;
- flash writes, factory reset, protection sub-commands (on purpose);
- restoring from a backup file;
- a real current limit below field-weakening speed (a firmware constant);
- streaming, or two signals sampled at the same instant (the firmware has neither);
- GET indices 11 to 13;
- anything specific to 081 (its new diagnostic data).

**Tested on the reference K2 Pro, 2026-12-20 (read only, printer idle, nothing moved):**

- start-up with this code: overrides verified, no write needed, motors ready;
- X, Y and E report parameter version 587; every id of the table answered on RAM and flash, no read error;
- `MOTOR_PARAM_DUMP SAVE=1` and its backup file, first through the read-only `motor_map.json` path, then with the 081 table: 77 parameters per axis, no read error, 1.5 s for three axes, no writable parameter different from its boot value;
- telemetry on X, Y and E at the rates above, no error, the RS-485 link stayed `ok`;
- telemetry during X/Y moves after `G28 X Y`: the controller signals follow the motion; one request in 5640 waited 0.5 s;
- one RAM write on X with the value it already had (`zazen_trigger_time_s` 1.0), the toolhead at rest at X150 Y150: verified read-back, backup file, no fault on any axis, 0.93 s for the command, `homed_axes` cleared. The encoders moved 0.0001 mm on X and nothing on Y, and the next `G28 X Y` triggered the endstops where they triggered before the write. With the motor at rest the re-initialisation does not move it; the re-home stays because a motor under load or in motion was not tested.

- a write that changes a value: `pos_kp` 300 to 280 on X, `G28 X Y`, four 100 mm moves at 300 mm/s with telemetry, then `MOTOR_PARAM_RESTORE` (280 back to 300, read back, `changed` empty on X and Y) and `G28 X Y`. No fault at any point; the endstops triggered within 0.03 mm of the previous homing.

The two telemetry runs of that test cannot rank the two values. Each request reads one signal, so `pos_ref` and `pos_fdb` are about 1.7 ms apart, and at 47 rad/s that alone is 0.08 rad, the size of the difference between them. Tuning needs both positions from one moment: the 10-tick buffers of 081 (`0x15`, `0x16`) or a measurement off the motor, such as the accelerometer.

- `MOTOR_PARAM_SET AXIS=XY PARAM=pos_kp VALUE=280`: one backup per axis, both read back, `G28 X Y`, moves along Y and both diagonals at 300 mm/s, then `MOTOR_PARAM_RESTORE` on both axes and `G28 X Y`. No fault.

**Not tested on hardware:**

- telemetry with the CFS busy.
