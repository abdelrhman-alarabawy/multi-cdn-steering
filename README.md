# Hassan multi-CDN steering

This repository contains the rule-based player described in *Choosing a CDN for the Next Video Segment*, a COMP 6851 Grand Challenge report by Abdelrhman Yasser Ahmed Md. Hassen at Concordia University.

## Run the worked example

With Python 3.7 or later, run the following command from the repository root. The example uses the Python standard library.

```sh
python -B demo.py
```

The first call checks all four CDNs and selects CDN 0. The second gives the same viewer a failed download on CDN 0 and updated readings for the next segment. The player checks the routes and selects CDN 1. Repeating that decision returns CDN 1 with zero additional probes. Assertions check each result.

## Use the player

The strategy module is `strategy/Team_Hassen23C.py`. The course simulator creates a `Strategy` instance per viewer, calls `on_start(ctx)`, and requests a CDN number through `select_cdn(ctx)` before each segment. The example provides the two explicit sets of inputs used in the report. Reproducing competition scores requires the course simulator and evaluation scenarios.
