# Saved Wi-Fi settings

Jesnieco reads the Wi-Fi pair saved by Vibe Mode. The device application calls
`app_config_load_wifi()` from the station worker. It does not embed a network
in the firmware image. Configure Wi-Fi on the device before testing HTTPS.

The caller supplies a dedicated `app_config_wifi_t` for the two synchronous
reads. Both `wifi_ssid` and `wifi_password` must exist. A missing password
does not select an open network. A stored empty string does. The maximum
SSID length is 32 bytes. Secured networks require an 8–63 character printable
ASCII passphrase or a 64-digit hexadecimal key.

On a failed read the loader clears the destination. On success, erase the
temporary credentials as soon as the station has copied them. Do not log
either field. Successful retrieval says nothing about connectivity. See the
[station and HTTPS implementation](../app_link/README.md) for the next step.
