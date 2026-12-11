# Kotona

*Finnish for "at home".* A home that responds to what's happening in it, built on
Home Assistant and AppDaemon.

## What it does

- **Music mode** - Apple TV album art drives the room. A Matter bulb takes the
  dominant colour and a Govee RGBIC floor lamp shows a vertical gradient.
- **Scenes** - Music, Natural, Warm and Off, switchable by Siri or the iPhone
  Action Button, with brightness that follows the sun.
- **Hearth** - in Warm mode two IKEA bulbs drift slowly and independently
  between neighbouring warm colours, like firelight.

## Interesting parts

- **Backpressure for a slow, metered actuator.** Per-segment colour on the Govee
  lamp exists only through a rate-limited cloud API (10 requests/min). The app
  keeps a desired state and a sent state, reconciles them with a single
  non-blocking dispatcher and a token bucket, and only paints once track changes
  settle - so skipping songs costs nothing and delays never pile up.
- **Measure, then fix.** The IKEA bulbs flashed and flickered at the start of a
  hue/saturation fade but faded cleanly when sent CIE xy. `hearth.py` keeps
  palettes in hue/saturation, because that's how people pick colours, and converts
  to xy on the way out.
- **Hardware quirks handled in one place.** Home Assistant drops the value of
  `rgb_color` for hs/xy bulbs, equal RGB renders blue on RGBIC LEDs, and setting
  a colour cancels a running Govee effect. Each workaround is documented next to
  the code that needs it.

## Layout

```
appdaemon/apps/              AppDaemon apps and their apps.yaml
homeassistant/packages/      Home Assistant helpers, scripts and automations
ship.sh                      check, commit, deploy and push
```

## Stack

Home Assistant OS, AppDaemon 4.5 (Python 3.12), Matter over Thread
(IKEA KAJPLATS), Govee H6076 via LAN and the Govee Platform API.
