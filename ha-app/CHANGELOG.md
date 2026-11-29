# Changelog

## 0.5.3

- The header icon sits on a white circle with a pink offset shadow, in light and dark
  mode, and the ClogBot name is centred beside it.

## 0.5.2

- In dark mode the header icon keeps its colours, with a thin white outline.
- Install guides for Docker, Synology and Unraid in the README.

## 0.5.1

- The header icon no longer sits on a white tile in dark mode.
- The ink circles on the Printers page are no longer cut off on wide screens.

## 0.5.0

- **New look:** a print-shop design with bold type, ink circles that fill to each
  tank's level, and a rubber stamp showing each printer's state. Works in light and
  dark mode and on phones.

## 0.4.2

- A newly added printer no longer prints a test page straight away: its first page is
  due one cycle after it's added. Use **Print test page** for one sooner.

## 0.4.1

- **Fix:** printers and history are now kept across updates and included in Home
  Assistant backups. Earlier versions saved them in a folder Home Assistant discards on
  every update, and didn't read the options on the Configuration tab. After updating,
  add your printer once more; from then on it stays.

## 0.4.0

- **Ink low** alerts: a Home Assistant entity and an `ink_low` webhook event when an ink
  reaches the printer's own low level (once per ink, and again after a refill).
- **Skip the test page if the printer was used** (off by default): uses the printer's page
  counter, read over SNMP. Adds **Last used** and **Pages printed** entities for printers
  that share their counter, and a `skipped` webhook event.
- **Scheduled nozzle check** (Epson, off by default): Epson's nozzle check pattern after
  every Nth test page, with a `nozzle_check` webhook event.

## 0.3.2

- Finds printers that answer at addresses other than /ipp/print, such as Brother
  printers (/ipp/port1), both when searching and in "Check printer".

## 0.3.1

- "Find printers on my network" is now a button instead of a text link.

## 0.3.0

- **Find printers on my network** when adding a printer: lists the AirPrint / IPP
  Everywhere printers and CUPS-shared printers it finds, and fills in the address.
- Clearer explanation of the printer ID.

## 0.2.0

- First Home Assistant app release.
- Opens from the Home Assistant sidebar, with no separate login.
- A device per printer over MQTT: status, last print, next print due, last result,
  printer state, overdue, ink levels and a "Print test page" button.
- Ten rotating test page designs and four ink levels (Light, Standard, Heavy, Full page).
- Nozzle check and head cleaning for Epson printers.
