# app_voice

Half-duplex voice I/O for ESP-Mosaico. The board's ES8311 handles are owned and
cached by the BSP. This component is their sole application user. It performs
no file, network or UI work. The device build uses `esp-mosaico-bsp`,
`esp_codec_dev` (from the BSP), `mbedtls` and `esp_common`. Enable
`CONFIG_CODEC_ES8311_SUPPORT=y` and add `app_voice` to the caller's
`PRIV_REQUIRES`.

Call `app_voice_init()` once at startup. On failure the caller can retry it.
Run recording and playback sequentially on a worker task, never an interrupt
or a UI callback. Calls use an exclusive nonblocking guard. Do not change
board audio power or use other codec consumers while a call is active.

Both directions use 16 kHz, signed 16-bit mono PCM, 32,000 bytes per second,
without a WAV header. Pass sample counts, not byte counts. The caller owns
the buffer and keeps it valid and exclusively accessible until return. PSRAM
is supported. No pointers are retained. Wipe or release recordings after use.

```c
// pcm points to capacity writable samples, pressed reads the physical key.
size_t count = 0;
esp_err_t err = app_voice_record(pcm, capacity, &count, pressed);
if (err == ESP_OK && count != 0) {
    err = app_voice_play(pcm, count, pressed);
}
```

The key callback must return quickly and must not reenter the audio API. It is
polled before opening the stream and between reads. Input gain is 24 dB. The
first 40 ms are discarded for codec settling. Early release can return zero
samples. The capture limit is capacity / 16,000 seconds plus setup and warmup.
Playback uses 50/100 volume, an internal 320-sample scratch frame and a 120 ms
silent tail to drain the DMA queue. Driver calls are synchronous, so the 20 ms
poll interval is nominal and there is no independent driver timeout.

The optional playback callback is polled before opening and before each
write, including the silent tail. On the first true result the worker stops
queueing samples and mutes and closes the speaker without waiting for the
remaining drain. Successful interruption returns `ESP_OK`. To catch taps
shorter than a codec write, supply a callback that consumes a latched button
press. Pass `NULL` to disable playback interruption.

Missing required arguments or invalid counts return `ESP_ERR_INVALID_ARG`. A busy or
uninitialized path returns `ESP_ERR_INVALID_STATE`. Device I/O or cleanup
failure returns `ESP_FAIL`. The stream is closed after every open attempt,
and the speaker muted before closing after successful open. A failed capture
clears its written region and publishes zero samples.
