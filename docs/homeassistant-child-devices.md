# Home Assistant: zones as child devices

PAI publishes each zone as its own Home Assistant device, as a
[child device](https://www.home-assistant.io/integrations/mqtt/#child-devices)
of the panel. Child devices, added to MQTT in Home Assistant 2026.11, model the
parts of one physical product. Before that, zone devices were linked to the
panel with `via_device`, which Home Assistant uses for devices reached
*through* a hub. With child devices:

- zones inherit the panel's area unless they are given their own,
- an action targeting the panel device also targets its zones' entities,
- removing the panel device removes its zones as well.

## Requirements

Requires Home Assistant **2026.11 or newer**. Older versions reject the zone
discovery payloads, and the zone entities are not set up. On older versions,
switch child devices off to keep the `via_device` zone devices:

```python
MQTT_HOMEASSISTANT_CHILD_DEVICES = False
```

Only zones change. Partitions, PGMs and system entities stay on the panel
device.

## Existing installations

The zone devices keep their identifiers, so Home Assistant converts them in
place. Device ids, entity ids, customisations and history are preserved.

Home Assistant only converts a device that the MQTT integration has not
already registered as a regular device since it was set up. After updating PAI,
**reload the MQTT integration once** (Settings → Devices & services →
MQTT → ⋮ → Reload) or restart Home Assistant. Until then the log shows
warnings like:

```
Unable to register MQTT device: ... identifiers registered as a device and as a child device by the same config entry
```

## Switching back

Home Assistant cannot turn a child device back into a regular device. If the
option is disabled after the zones were converted, or PAI is downgraded, the
zone entities keep working, but Home Assistant logs an
`Unable to register MQTT device` warning for each of them and the zones stay
child devices. To return to `via_device` zone devices, delete the zone devices
in Home Assistant (this also removes their entity registry entries, so
customisations are lost) and restart PAI.

---

*This change and its documentation were written with the help of AI (Claude) and tested on a live SP6000 panel.*
