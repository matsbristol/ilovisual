# Server pictures

One picture per chassis, plus the profile that tells `ilo_drives.py` where the drive bays
are in it. `python3 ilo_drives.py --list-models` prints the whole list with its source.

    <model>.png / .jpg    the picture
    <model>.json          template id, image file, and the face corners in image pixels
    <model>-check.png     written by `add_photo.py --check`; not committed

## The profile

```json
{
  "template": "dl360pg8-8sff",
  "image": "dl360pg8-8sff.jpg",
  "corners": [[63.6, 63.6], [2937.1, 63.6], [2928.5, 320.2], [73.6, 320.2]],
  "source": "photo supplied by the user"
}
```

`corners` are the four outer corners of the chassis **front face, rack ears included**, in
image pixels, in this order: top-left, top-right, bottom-right, bottom-left. The dashboard
solves a homography from the template's 1650 x (150 per U) face onto those four points, so
a picture taken slightly off-axis still lands its bays. Nothing else about the picture
matters: size, crop and margins are free.

## Where these came from

`dl360pg8-8sff.jpg` is a real product photo. Its corners were fitted to the eight drive
latches in the shot, which agrees with the measured face edges to 1.7% on pixel scale.

Every other picture is **drawn** by `make_pictures.py` from the same template geometry. They
are stand-ins: the proportions, bay grid, ports and LED positions are right, the vent
patterns, badges and trim are not. HPE's product photography is not redistributable, and the
free-licensed server photos on Wikimedia Commons are in-rack snapshots at an angle, which
cannot carry a bay overlay. A real photo always beats a drawing — add yours.

## Adding your own photo

Best results come from a straight-on shot of the front face on a plain background.

    python3 add_photo.py dl360g10-8sff ~/Downloads/dl360.jpg --auto --check

Then open `dl360g10-8sff-check.png` and look at the red outlines. If they sit on the
carriers, you are done. If not:

    --inset "4,0,-6,2"                       # nudge top,right,bottom,left by pixels
    --corners "236,1419 4256,1419 4244,1778 250,1778"   # or place the face by hand

Pass `--source "HPE QuickSpecs, DL360 Gen10"` to record where it came from; `--list-models`
shows that text. A photo added this way is never overwritten by `make_pictures.py` unless
you pass `--replace-photos`.

## Pictures and report size

Every picture is base64-embedded in the HTML report so it works offline. All 16 together add
about 900 KB. `python3 ilo_drives.py --no-picker` drops the picker and embeds only the
detected model, which brings the report back to about 120 KB.
