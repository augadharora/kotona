# Kotona

*Finnish for "at home".* A home that responds to what's happening in it, built on
Home Assistant and AppDaemon.

## What it does today

- **Music mode** - Apple TV album art drives the room. A Matter bulb takes the
  dominant colour and a Govee RGBIC floor lamp shows a vertical gradient.
- **Warm** - two IKEA bulbs breathe gently around chosen pastels, moving as a
  pair: as one brightens and grows more vivid, the other fades.
- **Afterglow** - a dimmer late-evening mode: deep orange floor lamp, one bulb
  looping slowly through teal, blue, lavender and sage.
- **Control** - iPhone Action Button and Siri cycle or pick modes directly.

See [docs/lighting.md](docs/lighting.md) for how it works and
[docs/roadmap.md](docs/roadmap.md) for what's next.

## Interesting parts

- **Backpressure for a slow, metered actuator.** Per-segment colour on the Govee
  lamp exists only through a rate-limited cloud API (10 requests/min). The app
  keeps a desired state and a sent state, reconciles them with a single
  non-blocking dispatcher and a token bucket, and only paints once track changes
  settle - so skipping songs costs nothing and delays never pile up.
- **Measure, then fix.** The IKEA bulbs flickered at the start of large
  hue/saturation fades but faded cleanly in CIE xy; Home Assistant's `xy_color`
  attribute turned out to be its own estimate, not what the bulb shows. Each
  finding is recorded in the code next to the workaround.
- **Two apps, one bulb.** A periodic scene refresh in one app kept switching on
  a lamp the other app had turned off. Found by lining up timestamps in Home
  Assistant's activity log, not by reading code.

## Layout

```
appdaemon/apps/<subsystem>/      AppDaemon code + its own .yaml config
homeassistant/packages/          Home Assistant helpers, scripts, automations
docs/                            one page per subsystem, plus the roadmap
ship.sh / save.sh                deploy-and-commit / pull-from-HA-and-commit
```

## Stack

Home Assistant OS, AppDaemon 4.5 (Python 3.12), Matter over Thread
(IKEA KAJPLATS), Govee H6076 via LAN and the Govee Platform API.
