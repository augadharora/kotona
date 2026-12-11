"""
hearth.py - slow fireplace / firefly drift for the mushroom and globe lamps.

Owns ONLY the bulbs listed under `bulbs:`. Never touches light.ikea_bulb or the
Govee lamp - those stay with appletv_colors.py.

How it works: each bulb runs its own loop. Every step picks a colour from its
palette (plus a little random jitter), a random duration, and sends ONE
light.turn_on with transition=duration. The bulb fades by itself. Bulbs have
independent random timing, so they never fall into step with each other.

Palette entries take either form:
    honey: [27, 72]                         # [hue 0-360, saturation 0-100]
    warm_white: {kelvin: 2700, boost: 15}   # real white LEDs, +15 points brighter
`boost` (optional, either form) adds percentage points of brightness whenever
that colour is shown.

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
import random

import appdaemon.plugins.hass.hassapi as hass


def hs_to_xy(hue, sat):
    """[hue 0-360, sat 0-100] -> CIE 1931 xy, via sRGB at full value.

    The KAJPLATS bulbs fade smoothly when sent xy_color, but flash and
    flicker for the first second of a fade sent as hs_color (measured
    10 Dec 2026). Palettes stay in hue/saturation because that's how
    people pick colours; only the wire format changes.
    """
    r, g, b = colorsys.hsv_to_rgb(hue / 360.0, sat / 100.0, 1.0)

    def lin(c):
        return ((c + 0.055) / 1.055) ** 2.4 if c > 0.04045 else c / 12.92

    r, g, b = lin(r), lin(g), lin(b)
    X = r * 0.4124 + g * 0.3576 + b * 0.1805
    Y = r * 0.2126 + g * 0.7152 + b * 0.0722
    Z = r * 0.0193 + g * 0.1192 + b * 0.9505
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
            if "step_seconds" in spec:
                s_lo, s_hi = spec["step_seconds"]
                cfg["step_seconds"] = (float(s_lo), float(s_hi))
            self.bulbs[name] = {"entity": spec["entity"], "palette": names,
                                "cfg": cfg, "last": None, "lit": False}

        self.hue_jitter = float(a.get("hue_jitter", 2))
        self.sat_jitter = float(a.get("sat_jitter", 4))
        self.kelvin_jitter = float(a.get("kelvin_jitter", 100))
        self.min_bri = int(a.get("min_brightness", 5))
        self.flare_chance = float(a.get("flare_chance", 0.2))
        # "xy" (default) or "hs" - how colours are sent to the bulbs.
        self.colour_space = str(a.get("colour_space", "xy"))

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
                hs = v["hs"]
                return {"hs": (float(hs[0]), float(hs[1])), "boost": boost}
            return {"hs": (float(v[0]), float(v[1])), "boost": 0.0}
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

    def _apply(self):
        self._gen += 1
        gen = self._gen
        if self._active():
            for name in self.bulbs:
                self.bulbs[name]["lit"] = False
                # Random start offset so the bulbs are out of step from the
                # very first fade.
                self.run_in(self._step, random.uniform(0.5, 4.0),
                            bulb=name, gen=gen, first=True)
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

    def _base_brightness(self, cfg):
        f = self._sun_factor()
        day, night = cfg["brightness_day"], cfg["brightness_night"]
        return day + (night - day) * f

    def _pick_colour(self, b):
        """Returns (name, service data for the colour, description, boost)."""
        choices = b["palette"]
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

        hue, sat = entry["hs"]
        hue = round((hue + random.uniform(-self.hue_jitter,
                                          self.hue_jitter)) % 360, 1)
        sat = round(max(0.0, min(100.0, sat + random.uniform(
            -self.sat_jitter, self.sat_jitter))), 1)
        if self.colour_space == "xy":
            x, y = hs_to_xy(hue, sat)
            return (name, {"xy_color": [x, y]},
                    f"hs({hue},{sat}) xy({x},{y})", entry["boost"])
        return name, {"hs_color": [hue, sat]}, f"hs({hue},{sat})", entry["boost"]

    def _clamp(self, bri):
        return int(round(max(self.min_bri, min(100, bri))))

    # ------------------------------------------------------------------
    def _step(self, kwargs):
        name, gen = kwargs["bulb"], kwargs["gen"]
        if gen != self._gen or not self._active():
            return
        b = self.bulbs[name]
        cfg = b["cfg"]
        base = self._base_brightness(cfg)
        wobble = cfg["brightness_wobble"]

        if self.style == "firefly":
            duration, bri, next_in = self._firefly(b, base, wobble)
        else:
            duration = random.uniform(*cfg["step_seconds"])
            bri = base + random.uniform(-wobble, wobble)
            if random.random() < self.flare_chance:
                bri = base + wobble * 1.4
            next_in = duration

        if kwargs.get("first"):
            duration, next_in = 3.0, 3.0     # gentle fade-in on mode entry

        if duration is not None:
            colour, data, desc, boost = self._pick_colour(b)
            bri = self._clamp(bri + boost)
            self.log(f"Hearth: {name} -> {colour} {desc} "
                     f"{bri}% over {duration:.0f}s")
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
