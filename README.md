# Choosing a CDN for the next video segment

[Open the player code](cdn_strategy.py). Start with `select_cdn` at the top. The course creates one player per viewer and asks it for a CDN number before each download.

1. **Join.** Check the available CDNs. A probe that returns 10 means 10 Mbps. Each distinct check costs 20 ms for that segment.
2. **Watch.** After a download, update the speed estimate for the CDN that delivered it.
3. **Handle trouble.** A failed route, or a low buffer combined with insufficient speed, can trigger fresh checks before the next download.
4. **Compare.** For an ordinary move, check that the rival beats the current CDN by enough to justify switching. The score uses the measured speed and price per GB. The `_score` function appears directly below `select_cdn`.

## Try the example

Run `python demo.py` with Python 3.7 or later. It uses the standard library. The first decision picks CDN 0 after four probes. When that route fails, the next decision picks CDN 1. Repeating the same decision costs zero extra probes.

## Reproduce the report

This repository accompanies *Choosing a CDN for the Next Video Segment*, a COMP 6851 Grand Challenge report by Abdelrhman Yasser Ahmed Md. Hassen. The [original submitted file at the revision cited in the report](https://github.com/abdelrhman-alarabawy/hassan-multi-cdn-steering/blob/348ecb380d9ac74bc5905cf88a822122f6e12d37/strategy/Team_Hassen23C.py) is available for comparison. Reproducing leaderboard scores requires the course runner and its scenarios.
