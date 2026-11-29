# ClogBot plan

ClogBot prints a small colour page on a schedule to keep idle inkjet print heads from drying out and clogging.
It runs as a standalone Docker service with a web admin, and as a Home Assistant app. Both come from one codebase and one image.

Status: phases 1–3 done; the app is published at github.com/partytimeexcellent/clogbot and installed on Home Assistant OS (0.3.2, 2026-11-28). Phase 5 in progress: ink-low alerts and skip-if-used built in 0.4.0. Phase 4 (USB and drivers) not started. Reviewed once (Fable, 2026-11-23); see "Decisions" for what changed. Day-one printer test done: [research/ET-2800.md](../research/ET-2800.md).

## Goals
- Works with any inkjet: AirPrint / IPP Everywhere without drivers, CUPS drivers when needed, USB as well as network.
- Several printers, each with its own settings, schedule and history.
- Safe when unattended: never blocks a printer with a paper-size prompt, never prints twice, never records a print that didn't happen.
- Easy to share: prebuilt images, clear docs, no Home Assistant needed.

## Non-goals (v1)
- Laser printers (they don't clog).
- Addressing individual ink channels. We send sRGB and the printer does the ink separation.
- Head cleaning for non-Epson printers. IPP has no standard maintenance command.

## How a print reaches the printer
Every job goes through a CUPS instance inside the container. It listens on a unix socket only, never on port 631. CUPS and cups-filters handle format conversion, so ClogBot never converts PDF, PWG raster, URF or JPEG itself.

| Printer `mode` | CUPS queue | Used for |
|---|---|---|
| `ipp` (default) | Driverless queue (`-m everywhere`) pointed at the printer's `ipp://` or `ipps://` URI | AirPrint / IPP Everywhere printers, such as the ET-2800 |
| `cups_remote` | None. Jobs go straight to `ipp://host:631/printers/<queue>` | Printers already shared from another CUPS server |
| `usb` | USB backend with a driver (Epson `escpr` or Gutenprint), or IPP-over-USB when the printer supports it | USB printers |
| `driver` | Network backend (`socket://`, `lpd://`) with a driver | Older network printers without AirPrint |

**Drivers bundled:** `escpr` (Epson) and Gutenprint only. HPLIP and Splix are left out.

**USB:** the whole USB bus is mapped in (`/dev/bus/usb`) with a Docker device rule (`c 189:* rwm`), so a printer power cycle doesn't break the connection. Printers are matched by USB serial number.

### Every job
1. **Pre-flight:** get the printer's attributes, which also wakes it. Skip and report if it is offline, out of paper, out of ink or in an error state. If it is busy or asleep, wait and try again later.
2. **Paper:** use `media-ready`, falling back to `media-default`, and the tray the printer reports. Never assume a size.
3. Send with `print-color-mode=color` and normal quality.
4. **Track:** poll `Get-Job-Attributes` until the job reaches a final state. Record success only on `completed`.
5. **Timeout:** cancel the job before retrying, so the page never prints twice.

## The test page
- The ClogBot logo (10 mm tall, in pure inks), the printer name, time, ink level and design.
- Solid cyan, magenta, yellow and black bands, tall enough to cover a whole print-head pass.
- Rendered in sRGB at the printer's resolution (360 dpi for the ET-2800), inside the reported margins.
- Four ink levels (`page:`), each an exact amount of every ink, logo included: `light`
  (1000 mm²), `standard` (2000 mm², the same as one 10 × 200 mm band), `heavy` (4000 mm²)
  and `full` (8000 mm², big bands). The old name `strip` means `standard`.
- Pages below `full` rotate through decorative designs (`designs.py`), chosen per printer
  with checkboxes in the web admin. Every design puts down the level's ink, uses only
  full-strength C/M/Y/K, has no part narrower than 5 mm, and ends with a solid check strip
  for spotting gaps. More ink adds rows, rings or copies rather than fattening shapes. The
  logo's ink comes off the check strip (or the end of each bar). A design that can't keep
  these rules at a level (Target at light), full pages, and paper narrower or shorter than
  a design print plain bars. The rotation moves on only after a successful print.
- Custom page: an uploaded PNG or JPEG only. No PDFs, so Ghostscript never runs on untrusted input.

## Scheduling
No cron. Each printer has:
- `every_days`: print when the last successful print is older than this. Default 7.
- `allowed_hours`, for example `09:00-20:00`, and the timezone from `TZ`.

Checks run hourly. If the printer or server was off when a print was due, ClogBot prints as soon as both are available.
An "overdue" event fires once a printer is more than `overdue_after_days` past due.
When several printers are due at once, the prints are spread a few minutes apart. Jobs for one printer run one at a time; different printers run in parallel.

## Skip if used recently (opt-in, off by default)
A total page counter can't show whether colour ink was used, so this stays off unless the user turns it on.
- **Source:** the SNMP page counter (`prtMarkerLifeCount`), read with a small built-in SNMP v2c client (community `public`). The ET-2800 reports it; IPP doesn't. Only for `ipp` printers, since a `cups_remote` address is the CUPS server.
- **Rule (built in 0.4.0):** the counter is read with every hourly status check. When it rises by more than the pages ClogBot printed since the last reading, that time becomes `last_used`, and the next test page is due `every_days` after the later of the last test page and `last_used`. A `skipped` event and history line mark the test page that wasn't needed.
- **Later idea:** use colour ink-level drops as a sign that colour was used.

## Epson maintenance (nozzle check, head cleaning)
IPP has no maintenance operation, but Epson printers accept their own remote-mode commands as a raw (`application/octet-stream`) IPP job. The ET-2800 printed a nozzle check this way over Wi-Fi.
- Commands built in ClogBot (the same bytes Gutenprint's `escputil` sends), sent straight to the printer, not through CUPS.
- Web admin and API: "Nozzle check" and "Clean heads" buttons, shown only for Epson printers.
- Cleaning uses a lot of ink: it needs a confirmation and has a cool-down (for example, once per 30 minutes, at most three a day). Encourage a nozzle check before and after.
- Built in 0.4.0: `nozzle_check_every` (0–52, off by default) prints a nozzle check right after every Nth scheduled test page (manual test pages count but don't trigger one; any nozzle check restarts the count), with a `nozzle_check` webhook event.

## Integrations
- **REST API:** used by the web admin and anything else, for example `POST /api/printers/{id}/print` and `GET /api/status`. Needs an API token. Inside Home Assistant, it is reached only through ingress.
- **Webhook:** one plain JSON POST to a configured URL. Events: `printed`, `skipped`, `failed`, `overdue`, `ink_low`. The URL must be `http(s)` and is validated.
- **MQTT (optional):** Home Assistant discovery creates one device per printer with these entities: status, last print, next due, last result, ink levels, and a "Print now" button. Inside Home Assistant the broker is found automatically (`services: mqtt:want`).
- Nothing else in v1: no per-service webhook templates and no Home Assistant notify calls.

## Configuration and state
- **Printers:** live in `printers.yaml`, owned by ClogBot and edited through the web admin in both versions. Hand edits are allowed while the service is stopped.
  - Standalone: `/config`
  - Home Assistant: `/data`
- **Global settings:**
  - Standalone: `clogbot.yaml` and environment variables
  - Home Assistant: the app's options
  - These cover log level, MQTT, webhook URL, timezone and default paper size.
- **State:** a JSON file, written atomically (write to a temp file, then rename), with history capped at 200 entries per printer.

```yaml
# printers.yaml
- id: et2800
  name: EcoTank
  mode: ipp
  uri: ipps://EPSONXXXXXX.local:631/ipp/print
  every_days: 7
  allowed_hours: "09:00-20:00"
  page: standard
  skip_if_used: false
- id: office
  name: Office inkjet
  mode: cups_remote
  uri: ipp://cups-server.local:631/printers/OfficeInkjet
  every_days: 4
```

## Web admin
- **Printers list:** status, ink levels, last and next print, and buttons to pause, print now and find the printer (flashes its lights, using `Identify-Printer`).
- **Add or edit a printer:** "Find printers on my network" (built in 0.3.0: probes port 631 across a private subnet and asks each answer with Get-Printer-Attributes, or CUPS-Get-Printers for CUPS servers, so it works without host networking; the subnet comes from the Supervisor in the app, from existing printers, or from the person), a manual URI or IP, and a USB device list. A "check" button uses `Validate-Job` and prints nothing.
- **Other pages:** history for each printer, a preview of the test page, global settings, a link to the CUPS admin page for `usb` and `driver` printers, and a log viewer.
- **Login (standalone):** password from `CLOGBOT_ADMIN_PASSWORD`. Turning the login off needs an explicit `CLOGBOT_AUTH=disabled`, not an empty password.

## Packaging
- **Image:** one image on GHCR, built for amd64 and aarch64, using a Debian slim base. Debian has the `printer-driver-escpr` package.
- **Contents:** the app starts `cupsd` itself and restarts it if it exits, so no s6-overlay is needed. Python asyncio with aiohttp and PyYAML. The test page is a hand-written PDF, so there is no Pillow. pysnmp (opt-in skip) come in later phases.
- **Standalone docker-compose:**
  - `ports: 8080:8080`. Host networking isn't needed, even for finding printers.
  - `/dev/bus/usb` mapped in with the device rule above.
  - `./config:/config` volume and the `TZ` variable.
- **Home Assistant app:**
  - No host networking: printers are added by IP or hostname, and the docs recommend a fixed DHCP address.
  - Ingress only. Without the API token, the server accepts connections only from `172.30.32.2` (the ingress proxy); Home Assistant signs people in, so there is no ClogBot login.
  - Detected by the `SUPERVISOR_TOKEN` variable. Config folder `/data`; options from `/data/options.json`.
  - `services: mqtt:want`; the broker comes from the Supervisor's `/services/mqtt`. `hassio_api: true` with the default role, only to read `/network/info` for "Find printers". No `homeassistant_api`; `usb: true` waits for phase 4.
  - Lives in `ha-app/` with `repository.yaml` at the root. `config.yaml` points at prebuilt per-arch images (`ghcr.io/partytimeexcellent/clogbot-{arch}`, amd64 and aarch64) built by `.github/workflows/release.yml` from a `v*` tag.
  - MQTT entities per printer: status, last print, next due, last result, printer state, overdue, ink low, one sensor per ink, and a Print button; last used and pages printed for printers with an SNMP page counter. One retained JSON state topic per printer, published when it changes; discovery is re-sent when Home Assistant restarts and cleared when a printer is removed.

## Testing
- **Unit tests:** scheduling, the skip rule, choosing the paper size, job state handling, and config loading.
- **CI:** CUPS's `ippeveprinter` simulator, configured to accept only PWG raster, only URF, or only JPEG. It can't reproduce sleep or paper-mismatch behaviour, so those are tested manually.
- **Real printers:**
  - ET-2800 over Wi-Fi (`ipp`) and over USB (`usb`, plus IPP-over-USB if it works)
  - `cups_remote` is tested against a CUPS server in a container, with the simulator as its printer

## Phases
1. **Core:** CUPS in the container, the `ipp` and `cups_remote` modes, pre-flight, paper selection, job tracking, the test page, scheduling, state, the REST API with token, the webhook, and a docker-compose file. Done when the ET-2800 prints on schedule from a container, and `cups_remote` passes against the simulator.
2. **Web admin** with login. Done when printers can be added, edited and tested without editing files.
3. **Home Assistant app** with MQTT entities. Done when it installs from the repo URL and shows a device per printer.
4. **USB and drivers:** `usb` and `driver` modes, `escpr` and Gutenprint, USB device list. Done when the ET-2800 prints over USB.
5. **Opt-in skip-if-used, ink-low events, docs for both installs, CI with the simulator, versioned releases.**

## Decisions
| Decision | Reason |
|---|---|
| Always print by default; skip is opt-in | A total page counter can't show colour use; ten black text pages would let the colour heads dry out. |
| Every job goes through internal CUPS | The ET-2800 (and most inkjets) take raster only; cups-filters already does this correctly. |
| No cron, "older than N days" | A missed run while the printer is off would otherwise be lost for a whole cycle. |
| No host networking inside Home Assistant | It would expose the admin page to the LAN and complicate ingress. |
| CUPS on a unix socket only | Avoids clashing with any other CUPS on port 631. |
| Slim drivers: `escpr` and Gutenprint | The ET-2800's driver is `escpr`. Splix targets lasers, and HPLIP is huge. |
| USB mapped as the whole bus | Device paths change on every power cycle. |
| One owner for printer config | Avoids the web admin and hand edits overwriting each other. |
| Simple CMYK test page | Fancy patterns get dithered and don't map to nozzles. |
| REST, webhook and MQTT only | Webhooks already reach ntfy, Node-RED, n8n and Home Assistant. |
| App supervises cupsd (no s6) | One less moving part; cupsd is the only other process. |
| Own small IPP client | Status, job tracking and cancel need only a handful of operations; it is easy to test against `ippeveprinter`. |
| `ipp://` upgrades to TLS automatically | The ET-2800 answers plain `ipp://` with HTTP 426 ("Upgrade Required"). |
| IPv4 preferred for printer host names | Link-local IPv6 for `.local` names failed with "No route to host" on macOS. |
| Printer IP in Docker, not `.local` | Containers don't resolve mDNS names without extra setup. |
| Repeated failures collapse | A printer that is off for days gives one history entry with a count and one `failed` event, not one per hour. |
| Never-printed printers are due at once | The first print after adding a printer also proves the setup works. |
| Web admin is plain HTML/JS with relative URLs | No build step or CDN; works offline and behind Home Assistant ingress. |
| Signed session cookie, password from the environment | Survives restarts without a session table; changing the password signs everyone out; no first-visit setup page for strangers on the LAN to claim. |
| Cookie requests that change things need an `X-ClogBot` header | Stops other websites from making your browser act on ClogBot (CSRF). |
| Status refreshed at every hourly check | Ink levels and maintenance buttons show up without waiting for a print. |
| Interval from 0.5 to 90 days, any value | Presets cover most needs; clog-prone printers need shorter ones. |
| Epson maintenance sent straight to the printer, not through CUPS | CUPS would try to convert the raw command. |
| At most 2 head cleanings per 6 hours | Epson's own advice; more cleanings mostly waste ink. |
