# ClogBot

An inkjet that sits unused dries out: the ink in the print head's nozzles thickens and
blocks them. ClogBot prevents that by printing a small colour page on a schedule, using
every ink, only when the printer hasn't printed for a while.

## Setup

1. Start the app, then open **ClogBot** from the sidebar.
2. Click **Add printer**, then **Find printers on my network** and **Search**. Pick your
   printer from the list, and ClogBot checks it can reach it (nothing prints). You can
   also type the printer's IP address, for example `192.168.1.50`, and click **Check printer**.
3. Choose how often to print, the hours printing is allowed, how much ink each page uses,
   and which designs to rotate through. Then save.

Use the printer's IP address and give the printer a fixed address in your router (a
"DHCP reservation"). Names ending in `.local` don't work inside apps.

The printer must support AirPrint / IPP Everywhere, as most network inkjets from the last
ten years do. USB printers are not supported yet.

## Home Assistant entities

If you have an MQTT broker (the **Mosquitto broker** app), ClogBot creates a device for each
printer, with no setup needed:

| Entity | What it shows |
| --- | --- |
| Status | `ok`, `due` (waiting for allowed hours), `printing`, `nozzle_check`, `head_cleaning`, `problem` (the last try failed), `overdue` or `paused`. The reason for the last result is an attribute. |
| Last print | When the last test page printed. |
| Next print due | When the next one is due. Empty while the printer is paused. |
| Last result | `printed`, `failed` or `deferred` (the printer was busy). |
| Printer state | `idle`, `processing` or `stopped`, from the printer itself. |
| Overdue | On when no page has printed for a few days past its due date. |
| Ink low | On when any ink is at or below the printer's own "low" level. Which inks is an attribute. |
| Last used | When someone else last printed, from the printer's page counter. Only for printers that share it. |
| Pages printed | The printer's total page count (diagnostic). Only for printers that share it. |
| Ink levels | One sensor per ink, in %, once the printer has reported them. |
| Print test page | A button that prints a test page now. |

If the MQTT integration hasn't been set up yet, Home Assistant offers it under
**Settings > Devices & services** once the broker is running.

To be told when a printer needs attention, make an automation that triggers on the
**Overdue** or **Ink low** entity turning on, or the **Status** changing to `problem`.

## Scheduled nozzle check

Epson printers only. Set **Nozzle check** in a printer's settings to print Epson's nozzle
check pattern after every 2nd, 4th or other test page; the form shows roughly how often
that is. Look at the pattern for gaps or missing lines: that's a clog starting. Each one
sends a `nozzle_check` webhook message, so an automation can remind you to look.

## Skip if used

Turn on **Skip the test page if the printer was used** in a printer's settings, and
ClogBot won't print a test page when someone has printed since the last one: the timer
starts again from that print. It knows from the printer's page counter, which can't tell
colour from black-only pages, so leave it off if you mostly print in black.
**Check printer** says whether your printer shares its counter.

## Options

- **Log level:** how much ClogBot writes to the Log tab.
- **Webhook URL:** optional. ClogBot sends a JSON message here when a page prints, fails
  or is overdue.
- **Home Assistant entities:** turn the MQTT device and entities on or off.
- **MQTT broker host, port, username, password:** only needed for a broker other than the
  one Home Assistant provides. Leave them empty to use the Mosquitto broker app.

## Notes

- **Find printers** tries the printing port (631) on each address in your home network and
  asks whatever answers what it is. It reads your network's address from Home Assistant,
  which is why the app asks for read-only access to the Supervisor API.

- Printer settings and print history are kept in the app's data, so they're included in
  Home Assistant backups.
- If you uninstall the app, delete the ClogBot devices under
  **Settings > Devices & services > MQTT** to remove their entities.
