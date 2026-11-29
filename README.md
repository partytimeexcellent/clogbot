<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/clogbot-logo-dark.svg">
    <img src="docs/images/clogbot-logo.svg" alt="ClogBot" width="420">
  </picture>
</h1>

Keeps idle inkjet printers from clogging by printing a small colour page on a schedule.

- Works with AirPrint / IPP Everywhere printers with no drivers, and with printers shared by another CUPS server. USB and driver printers are coming.
- Finds the printers on your network for you, with no host networking needed
- Handles several printers, each with its own schedule
- Optional: skip the test page when the printer was used recently, using its page counter
- Ink-low alerts by webhook and in Home Assistant
- Prints when the last successful print is older than N days, so a print missed while the printer was off happens as soon as it's back; a newly added printer prints its first page N days after it's added
- Never prints twice: jobs are tracked to completion and cancelled before any retry
- Web admin: add and edit printers, choose any interval, see ink levels and history
- Choose how much ink each print uses: light, standard, heavy or a full page
- Ten test page designs (chevrons, honeycomb, sunburst…) to rotate through, or plain bars. Each uses exactly the same ink as the bars at the chosen level and ends with a solid strip for spotting clogs
- Epson nozzle check and head cleaning from the web admin, over the network, and an optional nozzle check after every Nth test page
- Home Assistant app, opened from the sidebar, with a device per printer over MQTT: status, last print, next due, ink levels and a Print button
- REST API, webhook and MQTT

**Status:** phase 5 (alerts, skip-if-used, scheduled nozzle checks). See [docs/PLAN.md](docs/PLAN.md).

## Install

Pick whichever fits your setup:

- [Home Assistant](#home-assistant) (Home Assistant OS or Supervised)
- [Docker Compose](#docker-compose) (any Docker host, including Home Assistant Container or Core installs)
- [Docker without Compose](#docker-without-compose)
- [Synology NAS](#synology-nas)
- [Unraid](#unraid)

The Docker images are built for amd64 (most PCs and NAS boxes) and arm64 (for example a Raspberry Pi). None of these setups needs host networking: ClogBot finds printers on its own.

### Home Assistant

[![Add the ClogBot repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fpartytimeexcellent%2Fclogbot)

Click the button above, or go to **Settings > Apps > App store**, open the **⋮** menu, choose **Repositories** and add `https://github.com/partytimeexcellent/clogbot`. Then install **ClogBot**, start it, and open it from the sidebar. Setup is in the app's Documentation tab ([ha-app/DOCS.md](ha-app/DOCS.md)).

To update, use **⋮ > Check for updates** in the App store, then update ClogBot.

### Docker Compose

```bash
mkdir clogbot && cd clogbot
curl -fsSLO https://raw.githubusercontent.com/partytimeexcellent/clogbot/main/docker-compose.yml
echo 'CLOGBOT_ADMIN_PASSWORD=choose-a-long-password' > .env
docker compose up -d
```

Edit `TZ` in `docker-compose.yml` to your timezone first ([list of timezones](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)). Your printers and history are kept in the `config` folder next to it.

To update, run `docker compose pull && docker compose up -d`. To pin a version, change `latest` to a release such as `0.5.1`.

To build from source instead, clone the repo, swap the `image:` line for `build: .` in `docker-compose.yml`, and run `docker compose up -d --build`.

### Docker without Compose

```bash
docker run -d --name clogbot --restart unless-stopped \
  -p 8080:8080 \
  -v "$PWD/clogbot-config:/config" \
  -e TZ=America/New_York \
  -e CLOGBOT_ADMIN_PASSWORD=choose-a-long-password \
  ghcr.io/partytimeexcellent/clogbot:latest
```

To update, run `docker pull ghcr.io/partytimeexcellent/clogbot:latest`, then remove the container (`docker rm -f clogbot`) and run the command above again. Your printers are kept in `clogbot-config`.

### Synology NAS

For DSM 7.2 or later, which has **Container Manager**.

1. In **Package Center**, install **Container Manager**.
2. In **File Station**, open the `docker` shared folder (Container Manager creates it) and make a folder called `clogbot`.
3. Open **Container Manager > Project > Create**.
   - **Project name:** `clogbot`
   - **Path:** the `docker/clogbot` folder you just made
   - **Source:** *Create docker-compose.yml*, and paste this, with your own timezone and password:

     ```yaml
     services:
       clogbot:
         image: ghcr.io/partytimeexcellent/clogbot:latest
         container_name: clogbot
         restart: unless-stopped
         ports:
           - "8080:8080"
         volumes:
           - ./config:/config
         environment:
           - TZ=America/New_York
           - CLOGBOT_ADMIN_PASSWORD=choose-a-long-password
     ```

4. Click **Next** through the remaining steps (no web portal is needed), then **Done**. Container Manager downloads the image and starts ClogBot.
5. Open `http://<your-nas>:8080`.

If port 8080 is already used by something else on the NAS, change the first number only, for example `"8085:8080"`, and open port 8085 instead.

To update, open **Container Manager > Project**, select **clogbot**, choose **Stop**, then **Action > Build**. This downloads the newest image and starts ClogBot again. Your printers are kept in `docker/clogbot/config`.

If your NAS shares a printer itself (**Control Panel > External Devices**), it will show up in **Find printers** as a shared printer too. Use the printer's own address instead, so the test page goes straight to it.

### Unraid

1. Open the **Docker** tab and click **Add Container**.
2. Fill in:
   - **Name:** `clogbot`
   - **Repository:** `ghcr.io/partytimeexcellent/clogbot:latest`
   - **Network Type:** `bridge`
   - **WebUI:** `http://[IP]:[PORT:8080]/`
   - **Icon URL:** `https://raw.githubusercontent.com/partytimeexcellent/clogbot/main/src/clogbot/web/assets/icon-180.png`
3. Click **Add another Path, Port, Variable, Label or Device** for each of these:
   - **Port:** container port `8080`, host port `8080`, TCP
   - **Path:** container path `/config`, host path `/mnt/user/appdata/clogbot`
   - **Variable:** key `TZ`, value your timezone, such as `America/New_York`
   - **Variable:** key `CLOGBOT_ADMIN_PASSWORD`, value a password for the web admin (set **Display** to *Always* and **Password Mask** to *Mask*)
4. Click **Apply**, then open ClogBot from its icon on the Docker tab (**WebUI**).

To update, click **Check for Updates** at the bottom of the Docker tab, then **apply update** on ClogBot. Your printers are kept in `appdata/clogbot`.

### After installing

Open ClogBot (`http://<server>:8080` for the Docker setups), sign in with your password, and add your printer: **Find printers on my network** lists the ones it finds, or type its IP address. **Check printer** talks to the printer without printing anything.

You can also write `config/printers.yaml` by hand while ClogBot is stopped; see `config.example/printers.yaml`.

On first start ClogBot creates an API token in `config/api_token`. The file belongs to root (the container runs as root for CUPS), so read it through the container:

```bash
TOKEN=$(docker exec clogbot cat /config/api_token)
curl -H "Authorization: Bearer $TOKEN" http://localhost:8080/api/status
curl -X POST -H "Authorization: Bearer $TOKEN" "http://localhost:8080/api/printers/ecotank/print?wait=true"
```

## API

| Method | Path | What it does |
|---|---|---|
| GET | `/api/health` | Liveness check (no token needed) |
| GET | `/api/status` | All printers: last print, next due, ink levels |
| GET | `/api/printers/{id}` | One printer |
| GET | `/api/printers/{id}/history` | Past prints, newest first |
| POST | `/api/printers/{id}/print` | Print now. Add `?wait=true` to wait for the result. |
| POST | `/api/printers/{id}/refresh` | Re-read the printer's status and ink levels |
| POST | `/api/printers/{id}/identify` | Make the printer flash or beep |
| GET | `/api/printers/{id}/page.pdf` or `page.svg` | Preview the test page |
| POST | `/api/printers` | Add a printer (JSON, same fields as printers.yaml) |
| PUT | `/api/printers/{id}` | Change a printer's settings (only the fields you send) |
| DELETE | `/api/printers/{id}` | Remove a printer |
| POST | `/api/check` | Test `{"mode", "uri"}` without printing |
| GET | `/api/scan` | Networks worth searching for printers |
| POST | `/api/scan` | Find printers in `{"network": "192.168.1.0/24"}` (private networks, /22 or smaller) |
| POST | `/api/printers/{id}/nozzle-check` | Epson only: print a nozzle check pattern |
| POST | `/api/printers/{id}/clean-heads` | Epson only: clean the print head (at most 2 per 6 hours) |

## Webhook

Set `CLOGBOT_WEBHOOK_URL` to receive a JSON POST for these events:

- `printed`, `failed`: a test page printed, or couldn't be printed (a failure is sent once, not every hour while the printer stays off)
- `overdue`: no test page for `overdue_after_days` past its due date
- `skipped`: a test page wasn't needed because the printer was used (only with skip-if-used turned on)
- `nozzle_check`: a scheduled nozzle check printed, so it's time to look at the pattern
- `ink_low`: an ink reached the printer's own "low" level; sent once per ink, and again after a refill


```json
{"event": "printed", "printer_id": "ecotank", "printer_name": "EcoTank ET-2800",
 "time": "2026-11-23T10:00:00-05:00", "reason": "printed", "trigger": "schedule", "job_id": 12}
{"event": "ink_low", "printer_id": "ecotank", "printer_name": "EcoTank ET-2800",
 "time": "2026-11-23T10:00:00-05:00", "reason": "Black ink is low (12%)",
 "inks": [{"name": "Black ink", "level": 12, "low": 15}]}
```

## Skip if used

Off by default. Turn on **Skip the test page if the printer was used** for a printer, and ClogBot reads its total page counter over SNMP every hour. If the count went up by more than ClogBot's own pages, someone printed, and the timer starts again from then. The counter can't tell colour pages from black-only ones, so this suits printers that are used for colour now and then. **Check printer** says whether the printer shares its counter; most network printers do, with SNMP left on.

## MQTT (Docker)

ClogBot can create the same Home Assistant device and entities from Docker. Point it at your broker:

```yaml
    environment:
      - CLOGBOT_MQTT_HOST=192.168.1.10
      - CLOGBOT_MQTT_USERNAME=clogbot
      - CLOGBOT_MQTT_PASSWORD=${CLOGBOT_MQTT_PASSWORD:-}
```

Also available: `CLOGBOT_MQTT_PORT` (1883), `CLOGBOT_MQTT_TOPIC` (`clogbot`) and `CLOGBOT_DISCOVERY_PREFIX` (`homeassistant`).

## Development

```bash
uv sync
uv run pytest
```

Tests marked `simulator` use CUPS's `ippeveprinter` (included with macOS and the `cups-ipp-utils` package) to exercise real IPP print jobs.
