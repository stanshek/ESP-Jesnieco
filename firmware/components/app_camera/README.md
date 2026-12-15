# Camera preview and still capture

The voice worker is the sole caller. Calls are synchronous and non-reentrant.
Only enter the camera from the unlocked foreground view at the user's request.
Pass a nonblocking cancellation predicate that checks the session, lock, view
and deadline. The caller controls preview cadence, handles the user's shutter
and upload decisions, and checks authorization again before sending.

1. Call `app_camera_preview_open(cancel)` once to start the camera.
2. For each preview call `app_camera_preview_next(pixels, APP_CAMERA_PREVIEW_PIXELS, cancel)`
   and publish a copy only on success. The caller owns `pixels`, a reusable
   buffer for 76,800 native-endian RGB565 values in row-major order. Use
   PSRAM for this 150 KiB buffer. The adapter retains no pointer to it.
3. On a shutter action, call `app_camera_preview_shutter(&photo, cancel)`
   with an empty `app_camera_photo_t`. It encodes the last successful preview's
   original sensor frame. It never dequeues another frame. Keep the UI's
   copy visible during review. A shutter before the first frame fails.
4. On every exit call `app_camera_preview_close()` and erase the caller's
   scratch buffer. Close is safe after a shutter, cancellation or failure.
   Clear the UI copy when leaving review. Release the JPEG with
   `app_camera_release(&photo)` after use, including retakes and cancellations.

`app_camera_capture(&photo, cancel)` remains available for an authorized
single capture outside a preview session. It uses the same validation,
encoding and cleanup paths.

Power off before changing the modules. The adapter requests an identified
camera in the left slot for each session. The optional interaction board can
use the right slot. Both drivers share the BSP module manager until reboot.
The worker never switches the shared power rail or enables the flash.
There is no background preview, file storage or network operation in this
component.

The workspace BSP supplies `mosaico_module_camera`. Its Kconfig selects the
sensor drivers. The OV3640 profile uses 1024 × 768 and the SC101IOT profile
uses 1280 × 720. GPIO33 belongs to camera D2, so USB Serial/JTAG is disabled.
High-speed USB remains dedicated to ESP-Iris. Use the project's build script
because the BSP applies DVP and sensor patches during configuration.

Discovery waits up to 1000 ms. The driver discards two startup frames.
On warm-up failure the adapter closes and deletes the camera. The foreground
worker may open a new session once after 500 ms if cleanup succeeded.
The build uses the BSP examples' 1000 Hz FreeRTOS tick for sensor delays.
Each frame dequeue uses the BSP's 1000 ms timeout. A preview request makes
up to six attempts. If a dequeue times out with another attempt left and
no outstanding loan, the adapter restarts the stream once before retrying.
After a successful call, check `app_camera_preview_restarted()` and discard
stale shutter input before publishing a recovered frame. The original
45-second deadline stays in force. The single-shot API does not restart
the stream. The BSP already requeues frames
flagged invalid. The adapter returns any short loan before trying again.
Cancellation is checked before another attempt. Unexpected dimensions,
format, stride, oversize, a missing data pointer or a failed return end
the request. Only a complete frame can be displayed or encoded.

The adapter borrows at most one packed
UYVY frame and returns it when the next frame is requested or the session
ends. Preview uses a 2 × 2 sample average and a 90° counter-clockwise rotation
without mirroring. The OV3640 fills 240 × 320. The SC101IOT occupies 180 × 320,
with black bars of 30 px on each side. Sensor orientation is fixed in software.

The ESP-IDF hardware JPEG encoder uses quality 76, a 750 ms timeout
and a 256 KiB output buffer in PSRAM. The JPEG retains the sensor orientation.
The adapter checks the markers and trims up to 128 trailing fill bytes.
Use the returned byte count. The cancellation predicate runs between driver
calls, during conversion and after shutter cleanup. It cannot interrupt an
in-progress driver call.

The BSP owns the raw frame. The adapter returns it before deleting the camera,
which stops streaming, closes video and releases the slot. Any failure discards
the JPEG, including a failed frame return or camera deletion. A cleanup failure
triggers one cleanup retry. Any still-retained loan or handle must be released
before another capture can start. A persistent hardware failure may require a
reboot. `app_camera_release` uses Mbed TLS to erase the entire owned JPEG
allocation and clears both fields. Empty photos are safe to release again.

Discovery timeout maps to `ESP_ERR_NOT_FOUND`, cancellation to
`ESP_ERR_INVALID_STATE`, invalid arguments to `ESP_ERR_INVALID_ARG`. Driver
errors propagate. On a failed request the owning worker can call
`app_camera_last_stage()` to distinguish discovery, opening, warm-up, first
frame, later preview frames, restart, format, return, encoding and close. Successful
cleanup preserves the previous stage. Run `bash checks/camera/run.sh` from the Jesnieco root for
host checks with simulated hardware, including synthetic color charts for both
formats, same-frame shutter and cleanup failures. Verify actual exposure,
orientation, frame rate and camera availability on each installed sensor.
