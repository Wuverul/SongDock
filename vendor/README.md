# vendor/: bundled third-party code

`waveshare_epd/` - the drivers for the Waveshare 2.13" e-Paper HAT, copied unchanged
from Waveshare's e-Paper repository
(https://github.com/waveshareteam/e-Paper,
`RaspberryPi_JetsonNano/python/lib/waveshare_epd/`; V2 and V3 fetched 2026-10-24).
MIT licence: see the header at the top of each file. Bundled so a new dock doesn't
need the whole Waveshare repository installed.

| File | What it is |
|---|---|
| `epd2in13_V4.py` | the V4 panel driver (the tested one; the default) |
| `epd2in13_V3.py` | the V3 driver: works like V4 (partial updates) |
| `epd2in13_V2.py` | the V2 driver: full refreshes only until tested on a real panel |
| `epdconfig.py` | GPIO and SPI access, shared by all three |
| `__init__.py` | makes the folder a package |

`display.model` in config.toml (`v4`, `v3`, `v2`) picks the driver;
`songdock/screen/dock_status.py` wraps all three in one `Panel` interface. Don't edit
these files: keep them as Waveshare publishes them, so they can be updated by copying.
