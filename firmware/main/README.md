# Jesnieco device startup

ESP-IDF calls `app_main()` once. The composition root probes Iris, starts
NVS and Recovery, opens the UI bundle, initializes the display and screen
mirror, starts GSP and attaches the controller. It then starts the
[assistant](../components/app_assistant/README.md) and finally the
[optional interaction worker](../components/app_interaction/README.md).
The assistant owns the network lifecycle via app_link. The two workers
borrow the same UI controller for the lifetime of the device.

Bundle or display failures leave Recovery reachable. An assistant startup
failure is reported on screen. An unavailable interaction board does not
block the assistant or the screen. There are no drawing or input rules in
this component. See [the application guide](../README.md) for the build
and `idf_component.yml` for dependency pins and overrides.
