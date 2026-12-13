# ilo-drives

Visual drive dashboard for HPE ProLiant servers (iLO 5 / Redfish).

    pip install requests
    python3 ilo_drives.py --host <ilo-ip> --user <user>               # HTML report
    python3 ilo_drives.py --host <ilo-ip> --user <user> --serve 8080  # live dashboard
    python3 ilo_drives.py --demo                                      # sample data
    python3 ilo_drives.py --list-models                               # the chassis library

The report draws this server's drives in their real bays on a picture of the right chassis,
colours each bay by health, and mirrors HPE's Smart Carrier status LEDs. Click a bay for
serial, firmware, temperature, power-on hours and SSD life left.

Data collection speaks iLO 5 Redfish. The chassis pictures cover iLO 4 through iLO 6
hardware, so a Gen8 or Gen9 box can still be drawn from data you collect another way
(`--json` in, picker out) — but `--host` against an iLO 4 server is untested.

## Front panels

The chassis is detected from iLO: the model name, plus the drive boxes and bays the
controller reports. Override with `--chassis <id>`.

| Rack | Models |
|------|--------|
| 1U   | DL360p Gen8 8 SFF · DL360 Gen9 8 SFF / 4 LFF · DL360 Gen10 8 SFF / 10 SFF / 4 LFF · DL360 Gen11 8 SFF |
| 2U   | DL380p Gen8 8 SFF / 25 SFF · DL380 Gen9 12 LFF / 24 SFF · DL380 Gen10 8 LFF / 12 LFF / 8-24 SFF · DL385 Gen10 · DL380 Gen11 8 SFF |
| any  | `generic` — one tile per drive, in box/bay order |

Bay numbering follows HPE's user guides and the drive-bay ID label on the chassis: 1U SFF
stacks two carriers per column with the odd bay on top; 2U SFF runs upright carriers left to
right within each box; LFF rows run top to bottom, bays 1-4 left to right.

A panel is a 1650-unit-wide face, 150 units per rack U, which is also the geometry behind
every picture — see [photos/README.md](photos/README.md).

## Model picker

The report carries every model in the library, not just the detected one. The **Server
model** dropdown above the panel redraws the same drives on another chassis, which is how
you check a layout before buying, or look at a server you cannot reach. A line under the
panel says how many of the drives land in a front bay on that chassis and how many do not.

`--no-picker` embeds only the detected model and cuts the report from ~940 KB to about 120 KB.

## Pictures

`photos/` holds one picture per chassis. The DL360p Gen8 is a real photo; the rest are drawn
by `make_pictures.py` from the template geometry, because HPE's product shots are not
redistributable. Drop in your own with `add_photo.py` — both scripts need Pillow:

    pip install pillow
    python3 add_photo.py dl380g10-sff ~/Downloads/dl380.jpg --auto --check
    python3 make_pictures.py --force          # redraw the drawn ones

The **Photo / Diagram** toggle switches between the picture and the schematic drawing at any
time; the schematic is always available and needs no files.

## Other options

| Flag | Does |
|------|------|
| `--json` | print the normalised data and exit |
| `--check` | one-line status and a Nagios exit code |
| `--temp-warn N`, `--life-warn N` | thresholds for drive temperature and SSD life left |
| `--photo-profile PATH` | use a profile from somewhere other than `photos/` |
| `--no-photo` | always draw the schematic |
| `--columns N` | bays per row in the generic layout |

Exit code: 0 healthy, 1 warning, 2 critical, 3 could not reach iLO.
