"""
hearth.py - slow fireplace / firefly drift for the mushroom and globe lamps.

Owns ONLY the bulbs listed under `bulbs:`. Never touches light.ikea_bulb or the
Govee lamp - those stay with appletv_colors.py.

How it works: each bulb runs its own loop. Every step picks a colour from its
palette (plus a little random jitter), a random duration, and sends ONE
light.turn_on with transition=duration. The bulb fades by itself. Bulbs have
independent random timing, so they never fall into step with each other.

Palette entries take any of these forms:
    honey: [27, 72]                         # [hue 0-360, saturation 0-100]
    warm_white: {kelvin: 2700, boost: 15}   # real white LEDs, +15 points brighter
    pastel: {xy: [0.4512, 0.4021]}          # exact xy_color read from a bulb
    pastel: {hs: [12.8, 66.9], sat_up: 8}   # never paler than 66.9, up to 8 more vivid
`boost` (optional, either form) adds percentage points of brightness whenever
that colour is shown.

`colour_space: hs` sends hue/saturation instead of xy. Use it for colours
copied from a bulb's hs_color attribute: it reproduces exactly what the bulb
showed when set from the HA UI. When a bulb's colour doesn't change between
steps, only brightness is sent, so hs is flicker-free there.

`style: complement` drives every bulb from one slow shared wave
(`cycle_seconds` long). Each bulb sets its own `phase` in degrees, so with
phases 0 and 150 one lamp brightens and grows more vivid while the other
fades - related but never identical. Vibrancy trails brightness by `sat_lag`
degrees, so the two don't move in lockstep within a lamp either.

`mode_brightness_offset: {Afterglow: -8}` makes a mode dimmer (or brighter)
by that many points, centre and floor together.

`hands_off_modes: [Music]` - modes where another app owns the bulbs: hearth
neither drives them nor switches them off (idle_action is skipped there).

`off_entities: [light.x]` switches those lights off when an active mode starts,
and again whenever something turns them back on while the mode is active.

A bulb's `modes:` block overrides its settings in one mode:
    modes:
      Afterglow:
        palette: [teal, deep_blue, lavender, sage]
        palette_order: cycle      # walk the list in order and loop
        brightness: 30            # centre, ignores the sun and mode offsets
        brightness_wobble: 5      # 25-35
        colour_space: xy          # optional, per mode
Other active modes use the bulb's normal settings. `palette_order: cycle`
also works at bulb level.

Bulbs may override brightness_day, brightness_night, brightness_wobble and
step_seconds individually.

apps.yaml
---------
hearth:
  module: hearth
  class: Hearth
  mode_entity: input_select.light_mode
  active_modes: [Warm]
  idle_action: "off"
  style: fireplace
  bulbs:
    mushroom:
      entity: light.studio_mushroom_lamp
      palette: [warm_white, honey]
      brightness_day: 65
      brightness_night: 35
      brightness_wobble: 18
    globe:
      entity: light.studio_globe_lamp
      palette: [honey, ember]
      brightness_day: 50
      brightness_night: 28
      brightness_wobble: 25
  palette:
    warm_white: {kelvin: 2700, boost: 15}
    honey:      [27, 72]
    ember:      [24, 80]
  step_seconds: [5, 14]
  hue_jitter: 2
  sat_jitter: 4
  kelvin_jitter: 100
  min_brightness: 5
  flare_chance: 0.2
"""

import colorsys
import math
import random
import time

import appdaemon.plugins.hass.hassapi as hass


def hs_to_xy(hue, sat):
    """[hue 0-360, sat 0-100] -> CIE 1931 xy, exactly as Home Assistant does it.

    The KAJPLATS bulbs fade smoothly when sent xy_color, but flash and
    flicker for the first second of a fade sent as hs_color (measured
    10 Dec 2026). Palettes stay in hue/saturation because that's how
    people pick colours; only the wire format changes.

    The matrix must be Home Assistant's wide-gamut one (color_RGB_to_xy),
    not standard sRGB. With sRGB, pastel colours landed near the white
    point and the bulbs showed plain white (14 Dec 2026). With HA's
    matrix, a value read from a bulb's hs_color attribute renders the
    same colour it showed when set from the HA UI.
    """
    r, g, b = colorsys.hsv_to_rgb(hue / 360.0, sat / 100.0, 1.0)

    def lin(c):
        return ((c + 0.055) / 1.055) ** 2.4 if c > 0.04045 else c / 12.92

    r, g, b = lin(r), lin(g), lin(b)
    X = r * 0.664511 + g * 0.154324 + b * 0.162028
    Y = r * 0.283881 + g * 0.668433 + b * 0.047685
    Z = r * 0.000088 + g * 0.072310 + b * 0.986039
    total = X + Y + Z
    if total <= 0:
        return 0.3127, 0.3290          # D65 white
    return round(X / total, 4), round(Y / total, 4)


class Hearth(hass.Hass):

    def initialize(self):
        a = self.args
        self.mode_entity = a.get("mode_entity", "input_select.light_mode")
        self.active_modes = list(a.get("active_modes", ["Warm"]))
        self.idle_action = str(a.get("idle_action", "off"))
        # Modes where another app owns these bulbs (Music: appletv_colors.py).
        self.hands_off_modes = [str(m) for m in (a.get("hands_off_modes") or [])]
        self.style = str(a.get("style", "fireplace"))

        # Global defaults; each bulb may override these.
        lo, hi = a.get("step_seconds", [5, 14])
        self.defaults = {
            "step_seconds": (float(lo), float(hi)),
            "brightness_day": float(a.get("brightness_day", 50)),
            "brightness_night": float(a.get("brightness_night", 25)),
            "brightness_wobble": float(a.get("brightness_wobble", 20)),
        }

        self.palette = {}
        for k, v in (a.get("palette") or {}).items():
            entry = self._parse_colour(k, v)
            if entry:
                self.palette[k] = entry

        self.bulbs = {}
        for name, spec in (a.get("bulbs") or {}).items():
            names = [p for p in spec.get("palette", []) if p in self.palette]
            if not names:
                self.log(f"Bulb '{name}' has no valid palette entries - skipped",
                         level="ERROR")
                continue
            cfg = dict(self.defaults)
            for key in ("brightness_day", "brightness_night", "brightness_wobble"):
                if key in spec:
                    cfg[key] = float(spec[key])
            cfg["phase"] = float(spec.get("phase", 0))
            if "step_seconds" in spec:
                s_lo, s_hi = spec["step_seconds"]
                cfg["step_seconds"] = (float(s_lo), float(s_hi))
            # Per-mode settings. `palette_by_mode` is the older, colour-only form.
            modes = {}
            for mode, plist in (spec.get("palette_by_mode") or {}).items():
                modes.setdefault(str(mode), {})["palette"] = plist
            for mode, ms in (spec.get("modes") or {}).items():
                modes.setdefault(str(mode), {}).update(ms or {})
            for mode, ms in modes.items():
                if "palette" in ms:
                    ok = [p for p in ms["palette"] if p in self.palette]
                    if ok:
                        ms["palette"] = ok
                    else:
                        self.log(f"Bulb '{name}' palette for {mode} has no "
                                 f"valid entries - using its normal palette",
                                 level="ERROR")
                        del ms["palette"]
            self.bulbs[name] = {"entity": spec["entity"], "palette": names,
                                "order": str(spec.get("palette_order", "random")),
                                "modes": modes, "cfg": cfg, "last": None,
                                "lit": False, "sent": None, "idx": 0}

        self.hue_jitter = float(a.get("hue_jitter", 2))
        self.sat_jitter = float(a.get("sat_jitter", 4))
        self.kelvin_jitter = float(a.get("kelvin_jitter", 100))
        self.min_bri = int(a.get("min_brightness", 5))
        self.flare_chance = float(a.get("flare_chance", 0.2))
        # "xy" (default) or "hs" - how colours are sent to the bulbs.
        self.colour_space = str(a.get("colour_space", "xy"))
        # Lights to switch off whenever an active mode starts (e.g. a lamp
        # this app doesn't own but that shouldn't be lit in this mode).
        self.off_entities = list(a.get("off_entities", []) or [])
        # Per-mode brightness shift in percentage points, e.g. {Afterglow: -8}.
        # Shifts the centre and the floor together, so a dimmer mode keeps
        # the same gentle range, just lower.
        self.mode_offsets = {str(k): float(v) for k, v in
                             (a.get("mode_brightness_offset") or {}).items()}

        # Complement: both lamps follow one slow shared wave, each at its own
        # phase, so one rises while the other falls - related, never identical.
        self.cycle_seconds = float(a.get("cycle_seconds", 240))
        self.sat_lag = float(a.get("sat_lag", 45))   # degrees vibrancy trails brightness

        # Firefly: dim resting glow, occasional slow swell.
        self.swell_chance = float(a.get("swell_chance", 0.35))
        self.swell_seconds = a.get("swell_seconds", [4, 8])
        self.rest_seconds = a.get("rest_seconds", [6, 20])

        # Sun-driven brightness, same thresholds as appletv_colors.py.
        self.sun_entity = a.get("sun_entity", "sun.sun")
        self.elevation_day = float(a.get("elevation_day", 8.0))
        self.elevation_night = float(a.get("elevation_night", -6.0))

        # Bumped on every mode change. A step carrying an old generation
        # exits immediately - this is the guard against late callbacks.
        self._gen = 0

        self.listen_state(self._on_mode, self.mode_entity)
        for entity in self.off_entities:
            self.listen_state(self._on_off_entity, entity, new="on")
        self.log(f">>> Hearth up: {list(self.bulbs)} | style={self.style} | "
                 f"palette={list(self.palette)} | active in {self.active_modes} "
                 f"| mode={self._mode()}")
        self._apply()

    def _parse_colour(self, name, v):
        try:
            if isinstance(v, dict):
                boost = float(v.get("boost", 0))
                if "kelvin" in v:
                    return {"kelvin": float(v["kelvin"]), "boost": boost}
                if "xy" in v:
                    x, y = v["xy"]
                    return {"xy": (float(x), float(y)), "boost": boost}
                hs = v["hs"]
                return {"hs": (float(hs[0]), float(hs[1])), "boost": boost,
                        "sat_up": float(v.get("sat_up", 0))}
            return {"hs": (float(v[0]), float(v[1])), "boost": 0.0, "sat_up": 0.0}
        except Exception as e:
            self.log(f"Palette entry '{name}' unreadable ({v!r}): {e!r}",
                     level="ERROR")
            return None

    # ------------------------------------------------------------------
    def _mode(self):
        return self.get_state(self.mode_entity)

    def _active(self):
        return self._mode() in self.active_modes

    def _on_mode(self, entity, attribute, old, new, kwargs):
        if old != new:
            self.log(f"Mode {old} -> {new}")
            self._apply()

    def _on_off_entity(self, entity, attribute, old, new, kwargs):
        """Something switched on a light that must stay off in this mode -
        usually the main app re-applying its scene a moment after we did.
        Switch it off again once the other write has landed."""
        if self._active():
            self.log(f"Hearth: {entity} came on in {self._mode()} - switching off")
            self.run_in(lambda _k: self._call(entity, "turn_off", entity_id=entity),
                        0.5)

    def _apply(self):
        self._gen += 1
        gen = self._gen
        if self._active():
            for entity in self.off_entities:
                self._call(entity, "turn_off", entity_id=entity, transition=3)
            for name in self.bulbs:
                self.bulbs[name]["lit"] = False
                self.bulbs[name]["sent"] = None
                self.bulbs[name]["idx"] = 0
                # Random start offset so the bulbs are out of step from the
                # very first fade.
                self.run_in(self._step, random.uniform(0.5, 4.0),
                            bulb=name, gen=gen, first=True)
        elif self._mode() in self.hands_off_modes:
            self.log(f"Hearth: {self._mode()} belongs to another app - hands off")
        elif self.idle_action == "off":
            for name, b in self.bulbs.items():
                self._call(name, "turn_off", entity_id=b["entity"],
                           transition=3)

    # ------------------------------------------------------------------
    def _sun_factor(self):
        """0.0 full daylight, 1.0 properly dark."""
        try:
            elev = float(self.get_state(self.sun_entity, attribute="elevation"))
        except (TypeError, ValueError):
            return 1.0
        span = self.elevation_day - self.elevation_night
        return max(0.0, min(1.0, (self.elevation_day - elev) / span))

    def _mode_offset(self):
        return self.mode_offsets.get(self._mode(), 0.0)

    def _cfg(self, b):
        """This bulb's settings for the current mode."""
        cfg = dict(b["cfg"])
        cfg.update(palette=b["palette"], order=b["order"],
                   colour_space=self.colour_space, min_brightness=None,
                   fixed=None)
        ms = b["modes"].get(self._mode(), {})
        if "palette" in ms:
            cfg["palette"] = ms["palette"]
        if "palette_order" in ms:
            cfg["order"] = str(ms["palette_order"])
        if "colour_space" in ms:
            cfg["colour_space"] = str(ms["colour_space"])
        if "brightness" in ms:
            cfg["fixed"] = float(ms["brightness"])
        if "brightness_wobble" in ms:
            cfg["brightness_wobble"] = float(ms["brightness_wobble"])
        if "min_brightness" in ms:
            cfg["min_brightness"] = float(ms["min_brightness"])
        return cfg

    def _base_brightness(self, cfg):
        if cfg.get("fixed") is not None:
            return cfg["fixed"]          # explicit per-mode centre
        f = self._sun_factor()
        day, night = cfg["brightness_day"], cfg["brightness_night"]
        return day + (night - day) * f + self._mode_offset()

    def _wave(self, phase_deg, at):
        """Shared slow wave: (brightness level, vibrancy level), each 0..1."""
        theta = 2 * math.pi * at / self.cycle_seconds + math.radians(phase_deg)
        bri = 0.5 + 0.5 * math.sin(theta)
        sat = 0.5 + 0.5 * math.sin(theta - math.radians(self.sat_lag))
        return bri, sat

    def _pick_colour(self, b, cfg, sat_level=None):
        """Returns (name, service data for the colour, description, boost)."""
        choices = cfg["palette"]
        if cfg["order"] == "cycle":
            # Walk the palette in the order written, then wrap around.
            name = choices[b["idx"] % len(choices)]
            b["idx"] += 1
        else:
            if len(choices) > 1 and b["last"] in choices:
                choices = [c for c in choices if c != b["last"]]
            name = random.choice(choices)
        b["last"] = name
        entry = self.palette[name]

        if "kelvin" in entry:
            k = entry["kelvin"] + random.uniform(-self.kelvin_jitter,
                                                 self.kelvin_jitter)
            k = int(round(max(2200, min(6500, k))))
            return name, {"color_temp_kelvin": k}, f"{k}K", entry["boost"]

        if "xy" in entry:
            # Exact colour read from the bulb's xy_color attribute - sent
            # unchanged, no conversion and no jitter.
            x, y = entry["xy"]
            return name, {"xy_color": [x, y]}, f"xy({x},{y})", entry["boost"]

        hue, sat = entry["hs"]
        hue = round((hue + random.uniform(-self.hue_jitter,
                                          self.hue_jitter)) % 360, 1)
        if entry.get("sat_up") and sat_level is not None:
            # Complement style: vibrancy follows the shared wave.
            sat = round(min(100.0, sat + entry["sat_up"] * sat_level), 1)
        elif entry.get("sat_up"):
            # One-sided: the palette value is the palest the colour may be;
            # each step lands somewhere up to sat_up points more vivid.
            sat = round(min(100.0, sat + random.uniform(0, entry["sat_up"])), 1)
        else:
            sat = round(max(0.0, min(100.0, sat + random.uniform(
                -self.sat_jitter, self.sat_jitter))), 1)
        if cfg["colour_space"] == "xy":
            x, y = hs_to_xy(hue, sat)
            return (name, {"xy_color": [x, y]},
                    f"hs({hue},{sat}) xy({x},{y})", entry["boost"])
        return name, {"hs_color": [hue, sat]}, f"hs({hue},{sat})", entry["boost"]

    def _clamp(self, bri, cfg):
        if cfg.get("min_brightness") is not None:
            floor = cfg["min_brightness"]
        elif cfg.get("fixed") is not None:
            floor = cfg["fixed"] - cfg["brightness_wobble"]
        else:
            floor = self.min_bri + self._mode_offset()
        floor = max(1, floor)
        return int(round(max(floor, min(100, bri))))

    # ------------------------------------------------------------------
    def _step(self, kwargs):
        name, gen = kwargs["bulb"], kwargs["gen"]
        if gen != self._gen or not self._active():
            return
        b = self.bulbs[name]
        cfg = self._cfg(b)
        base = self._base_brightness(cfg)
        wobble = cfg["brightness_wobble"]

        level = None
        if self.style == "firefly":
            duration, bri, next_in = self._firefly(b, base, wobble)
        elif self.style == "complement":
            duration = random.uniform(*cfg["step_seconds"])
            level, sat_level = self._wave(cfg["phase"], time.time() + duration)
            bri = base + wobble * (2 * level - 1)
            next_in = duration
        else:
            duration = random.uniform(*cfg["step_seconds"])
            bri = base + random.uniform(-wobble, wobble)
            if random.random() < self.flare_chance:
                bri = base + wobble * 1.4
            next_in = duration

        if kwargs.get("first"):
            duration, next_in = 3.0, 3.0     # gentle fade-in on mode entry

        if duration is not None:
            colour, data, desc, boost = self._pick_colour(
                b, cfg, None if level is None else sat_level)
            bri = self._clamp(bri + boost, cfg)
            if data == b.get("sent"):
                # Same colour as last time: send brightness only. Re-sending
                # an unchanged colour is pointless and is what makes these
                # bulbs flicker at the start of a fade.
                self.log(f"Hearth: {name} -> {bri}% over {duration:.0f}s "
                         f"(holding {colour})")
                data = {}
            else:
                self.log(f"Hearth: {name} -> {colour} {desc} "
                         f"{bri}% over {duration:.0f}s")
                b["sent"] = dict(data)
            self._call(name, "turn_on", entity_id=b["entity"],
                       brightness_pct=bri, transition=round(duration, 1),
                       **data)

        self.run_in(self._step, next_in, bulb=name, gen=gen)

    def _firefly(self, b, base, wobble):
        """Returns (duration or None to send nothing, brightness, next_in)."""
        dim = base * 0.35
        if b["lit"]:
            b["lit"] = False
            d = random.uniform(*self.swell_seconds)
            return d, dim, d
        if random.random() < self.swell_chance:
            b["lit"] = True
            d = random.uniform(*self.swell_seconds)
            return d, base + wobble, d
        # Rest: hold the dim glow, check again later.
        return None, dim, random.uniform(*self.rest_seconds)

    def _call(self, name, action, **data):
        try:
            self.call_service(f"light/{action}", **data)
        except Exception as e:
            self.log(f"Hearth: {name} {action} failed: {e!r}", level="WARNING")