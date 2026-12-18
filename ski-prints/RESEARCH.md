# Research: making and selling the tiles (2026-12-17)

Planning numbers from web searches, not quotes. Replace with real quotes: upload `model.obj` (full colour) or `model.3mf` (multicolour) to Craftcloud, Shapeways, JLC3DP, Xometry and a local shop.

Assumptions: 152 x 152 x ~40 mm tile, ~500 cm3 solid, roughly 200-250 g printed with infill, 4 colours, about 12-14 h on a multicolour FDM printer plus 60-100 g of purge on an AMS-style printer.

## Cost per tile

| Route | Up-front | Cost per tile | Colour quality |
|---|---|---|---|
| Online farm, full-colour sandstone (OBJ + texture) | $0 | $60-120 landed | Best: painted texture, fine labels, brittle |
| Online farm, multicolour FDM | $0 | $50-90 | Few farms; ask first |
| Local print shop, multicolour FDM | $0 | ~$50-120 (about $0.15-0.30 per gram, or $7-15 per machine hour, plus a multicolour surcharge; one university charges $5 + $0.06/g for up to 4 colours) | Same as own printer; samples can be inspected |
| Own: Bambu Lab P2S + AMS 2 Pro combo (256 mm cube, 4 colours) | ~$700-800 (launch $799, sale $699) + ~$100-150 supplies | ~$15-25: filament ~300 g incl. purge $6-9, power ~$0.30, packaging $3-5, wear $2-3, ~15 min of your time | Flat-colour topo look, raised ribbons and text, no photo texture |
| Own: A1 mini + AMS lite | ~$300-350 | ~$15-25 | 180 mm bed barely fits 152 mm; slow |
| Own: H2C | ~$2,200 | ~$12-18 | Faster colour changes; overkill for an MVP |

Break-even against a farm at $60-90 a tile: about 12-20 sales for a P2S combo. At ~12 h a print one printer makes about 2 tiles a day.

## Pricing

List at **$89-119**. Comparables: a Park City raised-relief map sells at $99; Etsy printed trail-map tiles $25 single, $200-270 for large sets; wood ski-resort maps $140-300. Etsy fees are about 6.5% transaction + about 3% + $0.25 payment processing + $0.20 listing (roughly $10-13 on $99). Own printer: $99 - $20 - $12 = about $65 a tile (65%). Farm full-colour: $99 - $75 - $12 = about $12-35.

## Path

1. Build both exports (done: `model.obj` and `model.3mf`).
2. Get one local-shop quote and one sandstone test print; judge line widths and label legibility.
3. Buy a P2S combo once the 3MF slices cleanly and a listing is live.

## Sources

- All3DP, Craftcloud and Xometry service tests (April 2026); Craftcloud accepts 3MF and compares farms: https://all3dp.com/2/best-cheap-3d-printing-services/
- Bambu Lab pricing: https://all3dp.com/4/bambu-lab-p2s-now-available-in-the-u-s-h2c-preorders-open/ and https://all3dp.com/4/bambu-lab-anniversary-sale-includes-first-ever-discounts-for-p2s-h2s-h2c-machines/
- Shop rates: https://dreaming3d.net/blogs/news/how-much-does-3d-printing-cost-in-2026 and https://uwaterloo.ca/rapid-prototyping-centre/3d-printing/fdm-printing-information/fdm-materials-and-cost
- Comparable relief maps: https://www.worldmapsonline.com/park-city-mountain-resort-raised-relief-map and Etsy listings found by search
