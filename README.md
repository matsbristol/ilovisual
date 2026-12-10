# ilo-drives

Visual drive dashboard for HPE ProLiant Gen10 (iLO 5, Redfish).

    pip install requests
    python3 ilo_drives.py --host <ilo-ip> --user <user>               # HTML report
    python3 ilo_drives.py --host <ilo-ip> --user <user> --serve 8080  # live dashboard
    python3 ilo_drives.py --demo                                      # sample data

## Front panels
The chassis is detected from iLO: the model name, plus the drive boxes and bays the controller reports.
Built-in panels follow HPE's DL380 Gen10 drive box and bay numbering:

| --chassis        | Layout |
|------------------|--------|
| dl380g10-8lff    | Box 1 = media row (optional 2 drives), Box 2 = upper LFF row, Box 3 = lower LFF row, bays 1-4 left to right |
| dl380g10-12lff   | Box 1 / 2 / 3 = top / middle / bottom rows, bays 1-4 left to right |
| dl380g10-sff     | Box 1 / 2 / 3 side by side, 8 SFF bays each |
| generic          | Grid in box/bay order (any other model) |

Override detection with `--chassis`.

## Photo profiles
`photos/<chassis>.json` puts drives on a real photo. Each profile names an image and gives the four
outer corners of the front face (rack ears included) in image pixels, in this order:
top-left, top-right, bottom-right, bottom-left. The included profile uses a photo of a DL380 Gen10 8LFF.
To use another photo, for example one you downloaded from HPE's QuickSpecs, add a profile for it
next to the image. Then open the report and check that the bay outlines line up.

The photo itself (`photos/dl380g10-8lff.jpg`) is not in this repo. Put your own front-panel photo there,
or copy it from the earlier `ilo-drives.zip`. Without it, the report uses the drawn diagram.
