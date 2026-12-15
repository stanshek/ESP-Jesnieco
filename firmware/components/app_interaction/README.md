# Optional interaction board

Call `app_interaction_start(controller)` once from a task after the UI and
assistant are initialized. Keep the borrowed controller until reboot.
The call returns `ESP_ERR_INVALID_ARG` for a null controller or
`ESP_ERR_NO_MEM` if the worker cannot start. `ESP_OK` means the task was
created. Startup never waits for hardware detection.

Power off before attaching or removing the module. The worker owns one board
and shares the module manager with the camera. The BSP scans both slots
together and checks EEPROM type 0x16. The right slot has a 1500 ms discovery
window, followed by 300 ms for the left slot if no board matched. These are
claim timeouts. With no interaction board the worker exits quietly. The BSP
manager remains available until reboot for on-demand camera claims. An attached
camera is left unclaimed by this worker. Shared power stays on for display and
audio.

The low-priority FreeRTOS task uses the workspace BSP's
`mosaico_module_interact` and `mosaico_module_mgr`. Its manifest path resolves
in the official workspace assembled by `scripts/prepare.py`. Every sampling
pass checks the cached slot state, reads both pads, PIR motion and light, and
exchanges a value snapshot with `app_hello_environment`. The worker waits
30 ms between passes. The UI owns gesture policy and brightness limits.
Only a changed six-pixel frame is sent, with RGB channels in the range 0–255.
The driver prefers touch and falls back to GPIO for installed mechanical
switches. Motion indicates recent movement. Light is a filtered relative
level from 0 (dark) to 100 (bright). The BSP corrects S31 ADC polarity.

Facing the screen with USB at the bottom, the [installed board](https://docs.espressif.com/projects/esp-dev-kits/zh_CN/latest/esp32s31/_images/esp-mosaico-interact-connection.png)
uses the following PCB labels. The adapter translates both orientations.

| Slot | Upper pad | Lower pad | Strip, top to bottom | Upper and lower LEDs |
| --- | --- | --- | --- | --- |
| Right | KEY_R | KEY_L | 3, 2, 1, 0 | 4, 5 |
| Left | KEY_L | KEY_R | 0, 1, 2, 3 | 5, 4 |

Loss of the slot, three consecutive read failures or a frame write failure
publishes an absent sample and closes the board. The driver attempts to
clear the lights before release. Detection resumes on the next boot.
The adapter has no network, recording, PIN, approval or infrared commands.
