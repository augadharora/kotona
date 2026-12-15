# Lighting

## Fixtures

| Lamp | Entity | Notes |
|---|---|---|
| Govee floor lamp (left of TV) | `light.govee_floor_lamp` | RGBIC, 15 segments; whole-lamp colour over LAN, segments only via cloud API |
| Mushroom lamp (right of TV) | `light.studio_mushroom_lamp` | IKEA KAJPLATS, Matter over Thread |
| Globe lamp (corner) | `light.studio_globe_lamp` | IKEA KAJPLATS, Matter over Thread |
| Ricepaper lamp (centre) | `light.ikea_bulb` | IKEA KAJPLATS on an old wall dimmer - unstable power, kept off in Warm and Afterglow |

## Modes

`input_select.light_mode`: Music → Warm → Afterglow → Off. The Action Button runs
`script.cycle_light_mode`; each mode also has its own `script.set_mode_*` for Siri.

| Mode | Govee | Mushroom | Globe | Ricepaper |
|---|---|---|---|---|
| Music | album-art gradient | - | - | album-art primary colour |
| Warm | 2400 K | pastel, breathing 40-60% | pastel, breathing 40-60%, out of phase | off |
| Afterglow | deep orange 20% | pastel, 20-30% | loops teal → blue → lavender → sage, 25-35% | off |
| Off | off | off | off | off |

## Apps

- `appletv_colors` - Music mode and the per-mode Govee/ricepaper scenes.
- `hearth` - owns the mushroom and globe lamps in Warm and Afterglow. Both
  follow one slow shared wave at different phases, so they complement each
  other instead of moving in step. Per-mode colours, brightness and colour
  order are set in its config, not in code.

## Hardware findings

- KAJPLATS bulbs flicker at the start of a large hue/saturation fade; xy fades
  are smooth. Small or no colour changes in hs are fine.
- Home Assistant's `xy_color` for a bulb in `hs` mode is HA's estimate, not
  what the bulb shows. Copy `hs_color` when reproducing a colour set in Apple
  Home or the HA UI.
- Home Assistant converts hs to xy with a wide-gamut matrix; standard sRGB
  turns pastels into white.
- Setting a colour on the Govee lamp cancels a running effect; brightness
  does not.
- A scene that mentions a bulb at all, even at brightness 0, turns it on.
