# Changelog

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
