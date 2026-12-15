"""
appletv_colors.py

Apple TV album art -> the whole room: Govee floor lamp + mushroom and globe
bulbs (Music mode), plus the declarative scenes for every other mode.

COLOUR SELECTION (Music mode, Dec 2026 rework - issue #1)
----------------
album_palette.py turns the cover into one colour per lamp:
  Govee    = the cover's background (its outer edge); near off on black covers
  globe    = the colour that stands out most against the Govee
  mushroom = the strongest remaining colour, or white
  ricepaper (matter_entity) stays OFF in Music while its wall dimmer is unsafe
See album_palette.py for the rules and why. Brightness is the usual sun-curve
target scaled per lamp by how light the cover is.

The old colorgram scoring, saturation floors and invented "monochrome_hue"
are gone: they painted whole rooms the colour of a 0.3% accent and gave
black-and-white covers an amber that wasn't on them.

TWO-TIER RESPONSIVENESS
-----------------------
INSTANT TIER (LAN + Matter, unmetered, ~200ms) fires on every track change and
is now the whole of Music mode: one flat Govee colour plus both bulbs.
SETTLE TIER (Govee cloud gradient, metered) is OFF by default
(govee_gradient: false). With four lamps the room is the gradient. Set it to
true to paint Govee colour -> globe colour down the lamp after settle_seconds.

LAMP RENDERING
--------------
Equal RGB drive on RGBIC LEDs renders cool/blue, not neutral white, so whites
go to the Govee as color_temp_kelvin (its real white LEDs). Home Assistant
discards the darkness of an rgb colour for the IKEA bulbs, so every lamp gets
a full-intensity colour plus a separate brightness_pct. Bulbs get xy_color.

AMBIENT TRACKING
----------------
Every mode - Music and every declarative scene - scales brightness (and
colour temperature, where the scene defines one) on a single 0..1 ambient
factor. 0.0 is a bright room, 1.0 is a dark one. It comes from a real
illuminance sensor when lux_entity is configured, and falls back to sun
elevation otherwise. Scenes declare brightness_day / brightness_night pairs
instead of a flat brightness, and a slow timer re-applies them so a scene set
at 18:00 does not still be at 18:00 brightness at midnight.

apps.yaml
---------
appletv_color_sync:
  module: appletv_colors
  class: AppleTVColorSync
  ha_token: "eyJ..."
  govee_api_key: "1234abcd-..."
  govee_sku: "H6076"
  govee_device: "12:EE:D2:2D:46:46:3A:40"
  segment_count: 15
  band_count: 5
  max_segments_per_request: 7
  reverse_segments: false
  matter_entity: light.ikea_bulb
  govee_lan_entity: light.h6076_3a40
  max_calls_per_min: 60
  tick_seconds: 0.4
  bands_per_tick: 1
  settle_seconds: 2.0
  # Optional. Without it the ambient factor falls back to sun elevation.
  # lux_entity: sensor.lounge_illuminance
  # lux_day: 300
  # lux_night: 5
  scene_refresh_seconds: 120
  scenes:
    Natural:
      matter: {rgb: [255, 182, 193], brightness_day: 55, brightness_night: 30}
      govee: {effect: "calming lamp reverse", brightness_day: 55,
              brightness_night: 30}
    Warm:
      matter: {kelvin_day: 3200, kelvin_night: 2700,
               brightness_day: 70, brightness_night: 35}
      govee: {kelvin_day: 3200, kelvin_night: 2400,
              brightness_day: 60, brightness_night: 25}
    "Off":
      "off": true
"""

import appdaemon.plugins.hass.hassapi as hass

import colorsys
import io
import math
import re
import threading
import time
import urllib.parse
import uuid
from collections import deque, OrderedDict
from datetime import timedelta

import requests
from PIL import Image

import album_palette

GOVEE_CONTROL_URL = "https://openapi.api.govee.com/router/api/v1/device/control"

CAP_SEGMENT_COLOR = ("devices.capabilities.segment_color_setting", "segmentedColorRgb")
CAP_BRIGHTNESS = ("devices.capabilities.range", "brightness")
CAP_POWER = ("devices.capabilities.on_off", "powerSwitch")
CAP_COLOR_TEMP = ("devices.capabilities.color_setting", "colorTemperatureK")


# --------------------------------------------------------------------------
# Oklab
# --------------------------------------------------------------------------

def _cbrt(x):
    return math.copysign(abs(x) ** (1.0 / 3.0), x)


def _srgb_to_linear(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(c):
    c = max(0.0, min(1.0, c))
    v = 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1 / 2.4)) - 0.055
    return int(round(max(0.0, min(1.0, v)) * 255))


def rgb_to_oklab(r, g, b):
    lr, lg, lb = _srgb_to_linear(r), _srgb_to_linear(g), _srgb_to_linear(b)
    l = 0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb
    m = 0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb
    s = 0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb
    l_, m_, s_ = _cbrt(l), _cbrt(m), _cbrt(s)
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def oklab_to_rgb(lab):
    L, a, b = lab
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l, m, s = l_ ** 3, m_ ** 3, s_ ** 3
    lr = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    lg = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    lb = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return (_linear_to_srgb(lr), _linear_to_srgb(lg), _linear_to_srgb(lb))


def oklab_lerp(c1, c2, t):
    a = rgb_to_oklab(*c1)
    b = rgb_to_oklab(*c2)
    return oklab_to_rgb(tuple(a[i] + (b[i] - a[i]) * t for i in range(3)))


def oklab_distance(c1, c2):
    a = rgb_to_oklab(*c1)
    b = rgb_to_oklab(*c2)
    return 100.0 * math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3)))


def luminance(rgb):
    return (0.2126 * _srgb_to_linear(rgb[0])
            + 0.7152 * _srgb_to_linear(rgb[1])
            + 0.0722 * _srgb_to_linear(rgb[2]))


def saturation_of(rgb):
    return colorsys.rgb_to_hsv(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)[1]


class AppleTVColorSync(hass.Hass):

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def initialize(self):
        a = self.args

        self._tick_handle = None
        self._debounce_handle = None
        self._settle_handle = None
        self._scene_handle = None

        self.media_entity = a.get("media_entity", "media_player.apple_tv")
        self.matter_entity = a.get("matter_entity", "light.ikea_bulb")
        self.govee_lan_entity = a.get("govee_lan_entity")

        self.govee_sku = a["govee_sku"]
        self.govee_device = a["govee_device"]
        self.govee_key = a["govee_api_key"]

        # H6076 reports segment indices 0-14 and a limit of 7
        # segment ids per request.
        self.segment_count = int(a.get("segment_count", 15))
        self.max_segments_per_request = int(
            a.get("max_segments_per_request", 7))
        self.band_count = max(2, int(a.get("band_count", 3)))
        self.reverse_segments = bool(a.get("reverse_segments", False))
        # Explicit physical order, TOP of the lamp first. Overrides
        # reverse_segments. Discover it with identify_segments: true.
        self.segment_order = a.get("segment_order")
        self.identify_segments = bool(a.get("identify_segments", False))
        self.identify_interval = float(a.get("identify_interval", 3.0))

        # ---- paint speed ----
        # Total repaint time is roughly
        #     ceil(band_count / bands_per_tick) * tick_seconds + round trips
        # Set bands_per_tick to band_count for an instant snap.
        self.bands_per_tick = max(1, int(a.get("bands_per_tick", 1)))

        # ---- Music mode lamps ----
        # The ricepaper lamp (matter_entity) stays off in Music while its wall
        # dimmer is unsafe; the scenes and Off still use matter_entity.
        self.mushroom_entity = a.get("mushroom_entity", "light.studio_mushroom_lamp")
        self.globe_entity = a.get("globe_entity", "light.studio_globe_lamp")
        self.fill_enabled = bool(a.get("fill_enabled", False))
        self.govee_gradient = bool(a.get("govee_gradient", False))
        self.lamp_transition = float(a.get("lamp_transition", 1.0))
        self.white_kelvin = int(a.get("white_kelvin", 3200))

        # pacing
        self.tick_seconds = float(a.get("tick_seconds", 1.0))
        self.debounce_seconds = float(a.get("debounce_seconds", 0.8))
        self.settle_seconds = float(a.get("settle_seconds", 5.0))
        self.max_calls_per_min = int(a.get("max_calls_per_min", 60))
        self.fetch_timeout = float(a.get("fetch_timeout", 3.0))

        # ---- modes ----
        self.mode_entity = a.get("mode_entity", "input_select.light_mode")
        self.music_mode_value = a.get("music_mode_value", "Music")
        self.warm_mode_value = a.get("warm_mode_value", "Warm")
        self.off_mode_value = a.get("off_mode_value", "Off")
        # Declarative scene table. Any mode name found here is
        # rendered from config rather than from a code branch.
        self.scenes = a.get("scenes", {}) or {}
        self.brightness_override_entity = a.get(
            "brightness_override_entity", "input_number.music_brightness_override")

        # ---- ambient-driven brightness ----
        # Music mode at 55% is lovely after dark and glaring at 9am. Brightness
        # follows the room rather than the clock: at 60N the clock drifts by six
        # hours across the year but light level always means the same thing.
        #
        # A real illuminance sensor is used when lux_entity is set. Otherwise
        # sun elevation stands in for it - a decent proxy that knows nothing
        # about curtains, cloud, or the overhead light being on.
        self.sun_entity = a.get("sun_entity", "sun.sun")
        self.elevation_day = float(a.get("elevation_day", 8.0))
        self.elevation_night = float(a.get("elevation_night", -6.0))
        self.lux_entity = a.get("lux_entity")
        self.lux_day = float(a.get("lux_day", 300.0))
        self.lux_night = float(a.get("lux_night", 5.0))

        self.music_brightness_day = int(a.get("music_brightness_day", 18))
        self.music_brightness_night = int(a.get("music_brightness_night", 55))
        self.warm_brightness_day = int(a.get("warm_brightness_day", 60))
        self.warm_brightness_night = int(a.get("warm_brightness_night", 28))
        self.warm_kelvin_day = int(a.get("warm_kelvin_day", 3200))
        self.warm_kelvin_night = int(a.get("warm_kelvin_night", 2200))
        self.brightness_deadband = int(a.get("brightness_deadband", 3))
        self.kelvin_deadband = int(a.get("kelvin_deadband", 60))

        # How often a non-Music scene re-applies itself. 0 disables tracking
        # entirely and scenes become one-shot again.
        self.scene_refresh_seconds = float(a.get("scene_refresh_seconds", 120.0))

        self.repaint_delta_e = float(a.get("repaint_delta_e", 8.0))
        self.secondary_mix = float(a.get("secondary_mix", 1.0))

        # ---- dispatcher state ----
        self._bands = self._compute_bands()
        self._desired = None
        self._sent = [None] * len(self._bands)
        self._sent_brightness = None
        self._power_on = False

        self._palette = None
        self._pending_palette = None
        self._plan = None              # album_palette plan for the current cover
        self._plan_target = None       # brightness target it was last applied at
        self._generation = 0
        self._art_cache = OrderedDict()

        # ---- scene state ----
        self._active_scene = None      # (name, spec) currently being held
        self._scene_govee_bri = None   # last brightness actually sent to Govee

        self._call_times = deque()
        self._blocked_until = 0.0
        self._headers_logged = False
        self._lock = threading.Lock()
        self._session = requests.Session()

        if not self.govee_lan_entity:
            self.log("No govee_lan_entity - instant tier disabled and neutral "
                     "colours cannot use the white LEDs.", level="WARNING")

        self.listen_state(self._on_media_event, self.media_entity)
        self.listen_state(self._on_media_event, self.media_entity,
                          attribute="entity_picture")
        self.listen_state(self._on_mode_change, self.mode_entity)

        self._tick_handle = self.run_every(
            self._dispatch,
            self.datetime() + timedelta(seconds=2),
            self.tick_seconds,
        )

        source = self.lux_entity or f"{self.sun_entity} elevation"
        self.log(">>> Gradient Engine initialised "
                 f"({self.segment_count} segments -> {len(self._bands)} bands, "
                 f"settle {self.settle_seconds}s, "
                 f"ambient from {source}, "
                 f"mode={self._mode()}) <<<")

        if self.identify_segments:
            self.log("=== IDENTIFY SWEEP: normal syncing is disabled. "
                     "Watch the lamp and note the physical order. ===")
            self.run_in(self._identify_sweep, 2.0, i=0)
            return

        self._apply_mode(startup=True)

    def terminate(self):
        for name in ("_tick_handle", "_debounce_handle", "_settle_handle",
                     "_scene_handle"):
            handle = getattr(self, name, None)
            if handle:
                try:
                    self.cancel_timer(handle)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # 0. MODES
    # ------------------------------------------------------------------
    def _mode(self):
        state = self.get_state(self.mode_entity)
        if state in (None, "", "unknown", "unavailable"):
            # Missing helper - behave as before rather than going dark.
            return self.music_mode_value
        # Any other name is returned verbatim. It used to be checked against a
        # whitelist of Music/Warm/Off, which silently mapped every other scene
        # name - Natural included - onto Music, so _apply_mode took the music
        # branch and the scene never rendered.
        return state

    # ------------------------------------------------------------------
    # AMBIENT LIGHT
    # ------------------------------------------------------------------
    def _sun_factor(self):
        """0.0 in full daylight, 1.0 once properly dark, linear in between."""
        try:
            elevation = float(self.get_state(self.sun_entity,
                                             attribute="elevation"))
        except (TypeError, ValueError):
            return 1.0
        span = self.elevation_day - self.elevation_night
        if span <= 0:
            return 1.0
        f = (self.elevation_day - elevation) / span
        return max(0.0, min(1.0, f))

    def _ambient_factor(self):
        """0.0 bright room, 1.0 dark room.

        Uses a real illuminance sensor when one is configured, otherwise falls
        back to sun elevation. Lux is interpolated on a log scale because
        perceived brightness is logarithmic - 10 to 100 lux is a far bigger
        visual step than 900 to 990.
        """
        if self.lux_entity:
            try:
                lux = float(self.get_state(self.lux_entity))
            except (TypeError, ValueError):
                lux = None
            if lux is not None:
                hi = math.log10(max(self.lux_day, 1.0))
                lo = math.log10(max(self.lux_night, 0.1))
                if hi > lo:
                    f = (hi - math.log10(max(lux, 0.1))) / (hi - lo)
                    return max(0.0, min(1.0, f))
        return self._sun_factor()

    def _ambient_lerp(self, day, night):
        return day + (night - day) * self._ambient_factor()

    def _target_brightness(self):
        override = None
        if self.brightness_override_entity:
            try:
                value = float(self.get_state(self.brightness_override_entity))
                if value > 0:
                    override = int(value)
            except (TypeError, ValueError):
                pass
        if override is not None:
            return max(1, min(100, override))

        return max(1, min(100, int(round(self._ambient_lerp(
            self.music_brightness_day, self.music_brightness_night)))))

    def _warm_settings(self):
        bri = int(round(self._ambient_lerp(self.warm_brightness_day,
                                           self.warm_brightness_night)))
        kelvin = int(round(self._ambient_lerp(self.warm_kelvin_day,
                                              self.warm_kelvin_night)))
        return max(1, min(100, bri)), kelvin

    # ------------------------------------------------------------------
    # SCENE SPEC RESOLUTION
    # ------------------------------------------------------------------
    def _spec_brightness(self, block):
        """Resolve a scene block's brightness.

        `brightness` is a fixed value. `brightness_day` / `brightness_night`
        track the room exactly the way music mode does. Returns None when the
        block sets no brightness at all.

        Note that scenes are free to run in opposite directions: Warm goes
        BRIGHTER in daylight because it is functional light competing with a
        bright room, while Music goes DIMMER because it is ambience that only
        reads after dark. A single global curve could not express both.
        """
        if not isinstance(block, dict):
            return None
        if "brightness_day" in block or "brightness_night" in block:
            day = float(block.get("brightness_day", block.get("brightness", 60)))
            night = float(block.get("brightness_night", block.get("brightness", 30)))
            return max(1, min(100, int(round(self._ambient_lerp(day, night)))))
        if "brightness" in block:
            return max(1, min(100, int(block["brightness"])))
        return None

    def _spec_kelvin(self, block):
        """Same idea for colour temperature. Returns None when unset."""
        if not isinstance(block, dict):
            return None
        if "kelvin_day" in block or "kelvin_night" in block:
            day = float(block.get("kelvin_day", block.get("kelvin", 3200)))
            night = float(block.get("kelvin_night", block.get("kelvin", 2200)))
            return int(round(self._ambient_lerp(day, night)))
        if "kelvin" in block:
            return int(block["kelvin"])
        return None

    # ------------------------------------------------------------------
    def _on_mode_change(self, entity, attribute, old, new, kwargs):
        if old == new:
            return
        self.log(f"Light mode: {old} -> {new}")
        self.log(f"Known scenes: {sorted(self.scenes.keys())} "
                 f"| '{new}' in table: {new in self.scenes}")
        try:
            self._apply_mode()
        except Exception as e:
            import traceback
            self.log(f"Mode change FAILED: {e!r}", level="ERROR")
            for line in traceback.format_exc().splitlines():
                self.log(f"  {line}", level="ERROR")

    def _apply_mode(self, startup=False):
        mode = self._mode()

        if mode == self.music_mode_value:
            self.log("Mode: Music - clearing state, resyncing to artwork")
            self._cancel_scene_refresh()
            self._active_scene = None
            self._pending_palette = None
            self._palette = None
            self._plan = None
            self._plan_target = None
            if not self.fill_enabled:
                self.call_service("light/turn_off", entity_id=self.matter_entity)
            with self._lock:
                self._desired = None
                self._sent = [None] * len(self._bands)
                self._sent_brightness = None
                self._power_on = False
            if self.get_state(self.media_entity) == "playing":
                self._schedule_refresh()
            return

        self._cancel_pending()

        # Any other mode is a declarative scene from apps.yaml. Adding a scene
        # is a config edit - no code, and no new branch here.
        if mode in self.scenes:
            self._apply_scene(mode, self.scenes[mode])
        elif mode == self.off_mode_value:
            self._go_off()
        else:
            self._go_warm()

    def _apply_scene(self, name, spec):
        """Render one scene definition. Recognised keys:

        matter: {rgb: [r,g,b] | kelvin: K | kelvin_day/kelvin_night,
                 brightness: pct | brightness_day/brightness_night}
        govee:  {effect: "name" | diy_scene: ID | light_scene: ID |
                 rgb: [r,g,b] | kelvin: K | kelvin_day/kelvin_night,
                 brightness: pct | brightness_day/brightness_night}
        off:    true
        """
        if not isinstance(spec, dict):
            self.log(f"Scene '{name}' is {type(spec).__name__}, not a mapping - "
                     f"check indentation in apps.yaml. Got: {spec!r}",
                     level="ERROR")
            return

        self.log(f"Scene '{name}': {spec}")
        self._clear_state()

        # YAML parses a bare `off:` key as the boolean False, so accept both
        # forms rather than silently doing nothing.
        if spec.get("off") or spec.get(False):
            self._go_off()
            return

        # Registered here rather than at the end of the method: several of the
        # branches below return early, so anything placed after them would
        # never run for an effect scene or a plain LAN colour scene.
        self._active_scene = (name, spec)
        self._scene_govee_bri = None

        matter = spec.get("matter")
        m_bri = self._spec_brightness(matter)
        m_kelvin = self._spec_kelvin(matter)
        if matter:
            data = {"entity_id": self.matter_entity}
            if "rgb" in matter:
                data["rgb_color"] = list(matter["rgb"])
            elif m_kelvin is not None:
                data["color_temp_kelvin"] = m_kelvin
            if m_bri is not None:
                data["brightness_pct"] = m_bri
            try:
                self.call_service("light/turn_on", transition=2, **data)
            except Exception:
                self.call_service("light/turn_on", **data)

        govee = spec.get("govee")
        if not govee:
            self._arm_scene_refresh()
            return

        g_bri = self._spec_brightness(govee)
        g_kelvin = self._spec_kelvin(govee)

        # DIY and light scenes only exist on the cloud API - the LAN protocol
        # has no scene command at all.
        if "effect" in govee and self.govee_lan_entity:
            # govee2mqtt surfaces Govee scenes as HA light effects. This is the
            # easy path - no cloud call, no scene id to look up.
            data = {"entity_id": self.govee_lan_entity,
                    "effect": govee["effect"]}
            if g_bri is not None:
                data["brightness_pct"] = g_bri
                self._scene_govee_bri = g_bri
            self.call_service("light/turn_on", **data)
            self._arm_scene_refresh()
            return
        if "diy_scene" in govee:
            self._send(("devices.capabilities.dynamic_scene", "diyScene"),
                       int(govee["diy_scene"]))
        elif "light_scene" in govee:
            self._send(("devices.capabilities.dynamic_scene", "lightScene"),
                       govee["light_scene"])
        elif self.govee_lan_entity:
            data = {"entity_id": self.govee_lan_entity}
            if "rgb" in govee:
                data["rgb_color"] = list(govee["rgb"])
            elif g_kelvin is not None:
                data["color_temp_kelvin"] = g_kelvin
            if g_bri is not None:
                data["brightness_pct"] = g_bri
                self._scene_govee_bri = g_bri
            self.call_service("light/turn_on", **data)
            self._arm_scene_refresh()
            return

        # Brightness after a scene command, or the scene overrides it.
        if g_bri is not None:
            if self.govee_lan_entity:
                self.call_service("light/turn_on",
                                  entity_id=self.govee_lan_entity,
                                  brightness_pct=g_bri)
            else:
                self._enqueue_direct(CAP_BRIGHTNESS, g_bri)
            self._scene_govee_bri = g_bri

        self._arm_scene_refresh()

    # ------------------------------------------------------------------
    # SCENE TRACKING
    # ------------------------------------------------------------------
    def _arm_scene_refresh(self):
        self._cancel_scene_refresh()
        if self.scene_refresh_seconds > 0:
            self._scene_handle = self.run_every(
                self._refresh_scene,
                self.datetime() + timedelta(seconds=self.scene_refresh_seconds),
                self.scene_refresh_seconds)

    def _cancel_scene_refresh(self):
        if self._scene_handle:
            try:
                self.cancel_timer(self._scene_handle)
            except Exception:
                pass
            self._scene_handle = None

    def _refresh_scene(self, kwargs):
        """Re-apply the held scene so it tracks the room.

        The Matter bulb is re-asserted in full - colour as well as brightness -
        on every tick. It is a local call and costs nothing, and it makes a
        scene self-healing: anything that repaints the bulb behind our back
        (HomeKit, the Home app, another automation) is undone within
        scene_refresh_seconds rather than sticking until the next mode change.

        The Govee lamp gets brightness ONLY, and only once it has moved past
        the deadband. Setting an RGB or kelvin value cancels a running Govee
        scene, so a refresh that touched colour would kill 'calming lamp
        reverse' every couple of minutes.
        """
        if self._active_scene is None:
            self._cancel_scene_refresh()
            return

        name, spec = self._active_scene
        if self._mode() != name:
            # Mode changed without going through _apply_mode, or a scene is
            # stale. Stand down rather than fighting whatever is current.
            self._cancel_scene_refresh()
            self._active_scene = None
            return

        matter = spec.get("matter") or {}
        govee = spec.get("govee") or {}
        m_bri = self._spec_brightness(matter)
        m_kelvin = self._spec_kelvin(matter)
        g_bri = self._spec_brightness(govee)
        g_kelvin = self._spec_kelvin(govee)

        try:
            if matter:
                data = {"entity_id": self.matter_entity}
                if "rgb" in matter:
                    data["rgb_color"] = list(matter["rgb"])
                elif m_kelvin is not None:
                    data["color_temp_kelvin"] = m_kelvin
                if m_bri is not None:
                    data["brightness_pct"] = m_bri
                try:
                    self.call_service("light/turn_on", transition=3, **data)
                except Exception:
                    self.call_service("light/turn_on", **data)

            sent_govee = False
            if g_bri is not None:
                prev = self._scene_govee_bri
                if prev is None or abs(g_bri - prev) >= self.brightness_deadband:
                    if self.govee_lan_entity:
                        data = {"entity_id": self.govee_lan_entity,
                                "brightness_pct": g_bri}
                        # Never re-send colour to a lamp running an effect.
                        if "effect" not in govee:
                            if "rgb" in govee:
                                data["rgb_color"] = list(govee["rgb"])
                            elif g_kelvin is not None:
                                data["color_temp_kelvin"] = g_kelvin
                        self.call_service("light/turn_on", **data)
                    else:
                        self._enqueue_direct(CAP_BRIGHTNESS, g_bri)
                    self._scene_govee_bri = g_bri
                    sent_govee = True

            if sent_govee:
                self.log(f"Scene '{name}' tracking room: matter {m_bri}%, "
                         f"govee {g_bri}% "
                         f"(ambient factor {self._ambient_factor():.2f})")
        except Exception as e:
            self.log(f"Scene refresh failed: {e}", level="WARNING")

    # ------------------------------------------------------------------
    def _clear_state(self):
        with self._lock:
            self._desired = None
            self._sent = [None] * len(self._bands)
            self._sent_brightness = None
            self._power_on = False
        self._pending_palette = None
        self._palette = None
        self._plan = None
        self._plan_target = None
        self._cancel_scene_refresh()
        self._active_scene = None
        self._scene_govee_bri = None

    def _go_off(self):
        self._clear_state()
        self.call_service("light/turn_off", entity_id=self.matter_entity)
        if self.govee_lan_entity:
            self.call_service("light/turn_off", entity_id=self.govee_lan_entity)
        else:
            self._enqueue_direct(CAP_POWER, 0)

    def _go_warm(self):
        """Warm-white state. Also what music mode falls back to when paused.

        Only reached for a mode name that is neither Music, nor Off, nor in the
        scenes table - so with the current config it is effectively dead code.
        Warm itself is a declarative scene and renders through _apply_scene.
        """
        self._clear_state()
        bri, kelvin = self._warm_settings()

        try:
            self.call_service("light/turn_on", entity_id=self.matter_entity,
                              brightness_pct=min(100, bri + 15),
                              color_temp_kelvin=kelvin, transition=2)
        except Exception as e:
            self.log(f"Matter warm failed: {e}", level="WARNING")

        if self.govee_lan_entity:
            self.call_service("light/turn_on", entity_id=self.govee_lan_entity,
                              brightness_pct=bri, color_temp_kelvin=kelvin)
        else:
            self._enqueue_direct(CAP_COLOR_TEMP, kelvin)
            self._enqueue_direct(CAP_BRIGHTNESS, bri)

        self.log(f"Warm lights: {bri}% at {kelvin}K "
                 f"(ambient factor {self._ambient_factor():.2f})")

    # ------------------------------------------------------------------
    # 1. EVENTS
    # ------------------------------------------------------------------
    def _on_media_event(self, entity, attribute, old, new, kwargs):
        if self._mode() != self.music_mode_value:
            return

        state = self.get_state(self.media_entity)

        if state in ("paused", "idle", "standby", "off", "unavailable", None):
            # Pausing just stops updating. The lamp holds the last album's
            # colours rather than snapping to warm white.
            self._cancel_pending()
            return

        self._schedule_refresh()

    def _cancel_pending(self):
        for name in ("_debounce_handle", "_settle_handle"):
            handle = getattr(self, name, None)
            if handle:
                try:
                    self.cancel_timer(handle)
                except Exception:
                    pass
                setattr(self, name, None)

    def _schedule_refresh(self):
        self._generation += 1
        self._cancel_pending()
        self._debounce_handle = self.run_in(self._refresh_artwork,
                                            self.debounce_seconds,
                                            gen=self._generation)

    # ------------------------------------------------------------------
    # 2. ARTWORK -> PALETTE -> INSTANT TIER
    # ------------------------------------------------------------------
    def _refresh_artwork(self, kwargs):
        self._debounce_handle = None
        gen = kwargs.get("gen")

        picture = self.get_state(self.media_entity, attribute="entity_picture")
        if not picture:
            return

        cached = self._art_cache.get(picture)
        if cached:
            self._art_cache.move_to_end(picture)
            self._on_palette_ready(cached, gen, cached_hit=True)
            return

        try:
            image_url = urllib.parse.unquote(picture)
            if "mzstatic.com" in image_url:
                match = re.search(r'(https?://.*?mzstatic\.com[^\s&]+)', image_url)
                if not match:
                    raise ValueError("could not parse mzstatic URL")
                direct = (match.group(1)
                          .replace("{w}", "300").replace("{h}", "300")
                          .replace("{f}", "jpg").replace("{c}", "bb"))
                resp = self._session.get(direct, timeout=self.fetch_timeout)
            else:
                base = self.args.get("ha_url", "http://homeassistant:8123")
                headers = {"Authorization": f"Bearer {self.args['ha_token']}"}
                resp = self._session.get(f"{base}{picture}", headers=headers,
                                         timeout=self.fetch_timeout)

            if resp.status_code != 200:
                self.log(f"Artwork fetch returned {resp.status_code}",
                         level="WARNING")
                return

            if gen != self._generation:
                self.log("Artwork arrived stale - discarded")
                return

            result = self._extract_plan(io.BytesIO(resp.content))
            if result is None:
                return

            self._art_cache[picture] = result
            while len(self._art_cache) > 40:
                self._art_cache.popitem(last=False)

            self._on_palette_ready(result, gen)

        except Exception as e:
            self.log(f"Artwork error: {e}", level="WARNING")

    def _on_palette_ready(self, palette, gen, cached_hit=False):
        if gen != self._generation:
            return

        # Guarded in the callee rather than the caller because there are two
        # entry points: the cache hit above returns early and calls this
        # directly, so a check placed in _refresh_artwork would miss it. An
        # artwork fetch already in flight when the mode changes lands here.
        if self._mode() != self.music_mode_value:
            self.log("Palette ready but mode is no longer Music - discarded")
            return

        self._plan = palette
        tag = "cached" if cached_hit else f"background: {palette['background']}"
        target = self._target_brightness()
        self.log(f"Cover [{tag}] -> " + " | ".join(
            f"{role} {album_palette.describe(palette['lamps'][role], target)} "
            f"({palette['lamps'][role]['why']})" for role in ("govee", "mushroom", "globe")))
        self._apply_plan(palette, target, transition=self.lamp_transition)

        # ---- SETTLE TIER (optional cloud gradient) ----
        if not self.govee_gradient:
            return
        g, gl = palette["lamps"]["govee"], palette["lamps"]["globe"]
        if g["kind"] != "colour" or gl["kind"] != "colour":
            return
        self._pending_palette = (tuple(g["rgb"]), tuple(gl["rgb"]))
        if self._settle_handle:
            try:
                self.cancel_timer(self._settle_handle)
            except Exception:
                pass
        self._settle_handle = self.run_in(self._commit_gradient,
                                          self.settle_seconds, gen=gen)

    def _lamp_entities(self):
        return {"govee": self.govee_lan_entity, "mushroom": self.mushroom_entity,
                "globe": self.globe_entity}

    def _apply_plan(self, plan, target, transition=None, brightness_only=False):
        """Send one plan to the three Music lamps.

        Govee: rgb_color over LAN (it reports color_mode rgb, so RGB arrives
        exactly as sent), or color_temp_kelvin for whites so the real white
        LEDs are used - equal RGB renders blue on this lamp.
        Bulbs: xy_color (smooth fades; hs flickers on big hue jumps) or
        color_temp_kelvin. Brightness always travels separately, because HA
        discards the darkness of an rgb colour for these bulbs.
        """
        self._plan_target = target
        for role, entity in self._lamp_entities().items():
            if not entity:
                continue
            lamp = plan["lamps"][role]
            if lamp["kind"] == "off":
                if not brightness_only:
                    self.call_service("light/turn_off", entity_id=entity)
                continue
            data = {"entity_id": entity,
                    "brightness_pct": album_palette.brightness(lamp, target)}
            if not brightness_only:
                if lamp["kind"] == "white":
                    data["color_temp_kelvin"] = int(lamp["kelvin"])
                elif role == "govee":
                    data["rgb_color"] = list(lamp["rgb"])
                else:
                    data["xy_color"] = list(album_palette.hs_to_xy(*lamp["hs"]))
            if transition and role != "govee":
                data["transition"] = transition
            try:
                self.call_service("light/turn_on", **data)
            except Exception as e:
                self.log(f"{role} write failed: {e!r}", level="WARNING")
        if self.govee_lan_entity and not brightness_only:
            # The flat LAN write replaced every segment's colour.
            with self._lock:
                self._sent = [None] * len(self._bands)
                self._sent_brightness = target
                self._power_on = True

    def _track_brightness(self):
        """Music mode brightness follows the room (sun curve / lux) between
        tracks. Brightness only - never re-sends colour."""
        if not self._plan or self._plan_target is None:
            return
        target = self._target_brightness()
        if abs(target - self._plan_target) < self.brightness_deadband:
            return
        self.log(f"Music brightness target {self._plan_target}% -> {target}%")
        self._apply_plan(self._plan, target, transition=3, brightness_only=True)

    def _commit_gradient(self, kwargs):
        self._settle_handle = None
        if kwargs.get("gen") != self._generation:
            return
        if self._pending_palette is None:
            return
        # A settle timer can outlive a mode change if the change arrived
        # between the timer firing and this callback being scheduled.
        if self._mode() != self.music_mode_value:
            self.log("Settle fired but mode is no longer Music - discarded")
            return
        if self.get_state(self.media_entity) != "playing":
            return

        top_rgb, bottom_rgb = self._pending_palette
        self._palette = (top_rgb, bottom_rgb)

        n = len(self._bands)
        desired = []
        for segs, t in self._bands:
            desired.append((segs,
                            oklab_lerp(top_rgb, bottom_rgb,
                                       t * self.secondary_mix)))

        # Skip only when the lamp ALREADY SHOWS this gradient. The old check
        # compared palettes instead, so resuming the same track after a pause
        # looked unchanged and returned early - even though the LAN flash had
        # just overwritten every segment with the flat primary, leaving the bar
        # stuck on the flash colour with no gradient at all.
        already_correct = all(self._sent[i] == rgb
                              for i, (_segs, rgb) in enumerate(desired))
        if already_correct:
            self.log("Lamp already shows this gradient - nothing to paint")
            return

        with self._lock:
            self._desired = desired

        pending = sum(1 for i, (_, rgb) in enumerate(desired)
                      if self._sent[i] != rgb)
        self.log(f"Gradient committed - {pending} of {n} bands need painting")

    # ------------------------------------------------------------------
    # COLOUR EXTRACTION - see album_palette.py
    # ------------------------------------------------------------------
    def _extract_plan(self, image_data):
        started = time.time()
        img = Image.open(image_data).convert("RGB")
        plan = album_palette.plan(img)
        self.log(f"Cover analysed in {time.time() - started:.2f}s "
                 f"(lightness {plan['mean_L']}, edge "
                 + ", ".join(f"{k} {v:.0%}" for k, v in plan["edge"].items()) + ")")
        return plan

    def _compute_bands(self):
        """Returns a list of (segments, t) where t is the 0..1 position down
        the gradient. Bands are split to respect the device's limit on how
        many segment indices fit in one request - the H6076 reports
        size.max = 7 even though it has 15 segments.
        """
        if self.segment_order:
            idx = list(self.segment_order)
        else:
            idx = list(range(self.segment_count))
            if self.reverse_segments:
                idx.reverse()

        n = self.band_count
        step = len(idx) / n
        raw = [idx[int(round(i * step)):int(round((i + 1) * step))]
               for i in range(n)]
        raw = [b for b in raw if b]

        out = []
        for i, segs in enumerate(raw):
            t = (i / (len(raw) - 1)) if len(raw) > 1 else 0.0
            # split oversized bands into several requests at the same colour
            for j in range(0, len(segs), self.max_segments_per_request):
                out.append((segs[j:j + self.max_segments_per_request], t))

        self.log(f"Band layout (top to bottom): "
                 f"{[(s, round(t, 2)) for s, t in out]}")
        return out

    # ------------------------------------------------------------------
    # DIAGNOSTIC: map segment index to physical position
    # ------------------------------------------------------------------
    def _identify_sweep(self, kwargs):
        """Lights one segment at a time, bottom colour vs top colour, logging
        which index it just set. Watch the lamp and write down the order you
        see them light up from the top down - that is your segment_order.
        """
        i = kwargs.get("i", 0)
        if i >= self.segment_count:
            self.log("=== IDENTIFY SWEEP COMPLETE ===")
            self.log("Note the order the segments lit from TOP to BOTTOM, then "
                     "set segment_order in apps.yaml and remove "
                     "identify_segments.")
            return

        # everything dim, the one under test bright white
        for other in range(self.segment_count):
            if other != i:
                self._send(CAP_SEGMENT_COLOR,
                           {"segment": [other], "rgb": 0x101010})
        self._send(CAP_SEGMENT_COLOR, {"segment": [i], "rgb": 0xFFFFFF})
        self.log(f"IDENTIFY: segment index {i} is now WHITE, rest are dim")

        self.run_in(self._identify_sweep, self.identify_interval, i=i + 1)

    # ------------------------------------------------------------------
    # 3. DISPATCHER
    # ------------------------------------------------------------------
    def _dispatch(self, kwargs):
        if not self._lock.acquire(blocking=False):
            return
        try:
            if time.time() < self._blocked_until:
                return
            if self._mode() != self.music_mode_value:
                return
            if self.get_state(self.media_entity) != "playing":
                return
            if self._desired is None:
                self._track_brightness()
                return

            if not self._power_on:
                if self.govee_lan_entity:
                    self.call_service("light/turn_on",
                                      entity_id=self.govee_lan_entity)
                    self._power_on = True
                elif self._budget_ok():
                    if self._send(CAP_POWER, 1):
                        self._power_on = True
                    return
                else:
                    return

            # bands_per_tick controls how fast the gradient paints. 1 gives the
            # slow wipe; setting it to the band count paints the whole gradient
            # in one tick. Combined with tick_seconds this is the paint speed.
            painted = 0
            for i in range(len(self._desired)):
                if painted >= self.bands_per_tick:
                    return
                segs, rgb = self._desired[i]
                if self._sent[i] != rgb:
                    if not self._budget_ok():
                        return
                    if self._send(CAP_SEGMENT_COLOR,
                                  {"segment": segs,
                                   "rgb": (rgb[0] << 16) | (rgb[1] << 8) | rgb[2]}):
                        self._sent[i] = rgb
                    painted += 1
            if painted:
                return

            # Brightness follows the room continuously, so the lamp dims itself
            # through the evening without any extra timer. The deadband stops
            # this firing on every single tick.
            target = self._target_brightness()
            if (self._sent_brightness is None
                    or abs(self._sent_brightness - target)
                    >= self.brightness_deadband):
                if self.govee_lan_entity:
                    self.call_service("light/turn_on",
                                      entity_id=self.govee_lan_entity,
                                      brightness_pct=target)
                    self._sent_brightness = target
                elif self._budget_ok():
                    if self._send(CAP_BRIGHTNESS, target):
                        self._sent_brightness = target
                if self._plan:
                    self._apply_plan(self._plan, target, transition=3,
                                     brightness_only=True)
        except Exception as e:
            self.log(f"Dispatch error: {e}", level="WARNING")
        finally:
            self._lock.release()

    # ------------------------------------------------------------------
    # 4. TOKEN BUCKET + 429 BACKOFF
    # ------------------------------------------------------------------
    def _budget_ok(self):
        now = time.time()
        while self._call_times and now - self._call_times[0] > 60.0:
            self._call_times.popleft()
        return len(self._call_times) < self.max_calls_per_min

    def _enqueue_direct(self, capability, value):
        if self._budget_ok():
            self._send(capability, value)

    def _send(self, capability, value):
        cap_type, instance = capability
        payload = {
            "requestId": str(uuid.uuid4()),
            "payload": {
                "sku": self.govee_sku,
                "device": self.govee_device,
                "capability": {
                    "type": cap_type,
                    "instance": instance,
                    "value": value,
                },
            },
        }
        headers = {
            "Govee-API-Key": self.govee_key,
            "Content-Type": "application/json",
        }

        started = time.time()
        self._call_times.append(started)
        try:
            r = self._session.post(GOVEE_CONTROL_URL, json=payload,
                                   headers=headers, timeout=10)
        except Exception as e:
            self.log(f"Govee request failed: {e}", level="WARNING")
            return False

        elapsed = time.time() - started

        if not self._headers_logged:
            self._headers_logged = True
            self.log(f"Govee response headers: {dict(r.headers)}")

        if r.status_code == 429:
            retry = int(r.headers.get("Retry-After", 30))
            self._blocked_until = time.time() + retry + 1
            self.log(f"429 from Govee - backing off {retry}s", level="WARNING")
            return False

        if r.status_code != 200:
            self.log(f"Govee HTTP {r.status_code}: {r.text[:200]}", level="WARNING")
            return False

        try:
            body = r.json()
            if body.get("code") not in (200, None):
                self.log(f"Govee API error: {body.get('msg')} {body}",
                         level="WARNING")
                return False
        except Exception:
            pass

        remaining = (r.headers.get("API-RateLimit-Remaining")
                     or r.headers.get("api-ratelimit-remaining")
                     or f"~{self.max_calls_per_min - len(self._call_times)}")
        self.log(f"{instance} -> {value} in {elapsed:.2f}s "
                 f"(budget left: {remaining})")
        return True
