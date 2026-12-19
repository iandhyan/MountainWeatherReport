"""The cover of the daily "what's open" video: a ski shell in the state's flag colours, and one lift ticket per resort hanging from
its zipper pull on a wire. Pure: resort rows (app/dailypost.py), drawn mountains and font bytes in, self-contained HTML out. The
jacket's colours are the post's own artwork, different for each state (the owner approved this design). The style is shared with the
website (app.css): Barlow Condensed, the ink colour, white cards, gold for new this week and green for new today, no texture and
no shadow on text. Tickets are white with the jacket's colour across the top.

The page is 540 CSS pixels wide, photographed with two device pixels each. Up to six tickets fit one 675 pixel (4:5) frame; with
more the page is taller and scripts/make_daily_post.py scrolls down it, the title band pinned."""
from __future__ import annotations

import base64
import html
import math
from datetime import date

from .resorts import RESORTS as _ALL

W, FRAME, HEAD = 540, 675, 102                       # page width, the height of one slide, the title band
HX, HY = 270, 171                                    # the one hole in the zipper pull, which every wire goes through
# five and six tickets squeezed into the one frame: (ticket side, first middle y, step down to the next, on the other side).
# All lean the same, so that no two on one side overlap and every name is clear.
SQUEEZED = {5: (150, 282, 76), 6: (128, 270, 65.6)}
ART_W, ART_H = 480, 236                              # the mountain picture, in pixels (drawn at 240 x 118 on the card)
SWAY_DEG, SWAY_S = 1.5, 1.9                          # how far a hanging ticket swings, and how long one swing there and back takes
STATES = {r["id"]: r["state"] for r in _ALL}

# the three parts of what is open: CSS colour of its bars and dots, and the words in the key
TIERS = (("already", "#17213d", "Already open"), ("sunday", "#f29f05", "New this week"), ("yesterday", "#12a84f", "New today"))
# a shell per state, in its flag's colours: body, upper stripe, lower stripe, piping
SHELLS = {"CO": ("#002868", "#ffffff", "#bf0a30", "#ffd100"),
          "UT": ("#0b2349", "#ffffff", "#b30838", "#ffb71b"),
          "WY": ("#002868", "#ffffff", "#bf0a30", "#ffffff"),
          "MT": ("#0b2d6b", "#ffd100", "#ffffff", "#ffd100"),
          "CA": ("#4a2c1d", "#ffffff", "#b71234", "#00843d")}
CHEST = {"CO": ("#bf0a30", "#ffd100", "#ffffff")}     # chest stripes and their borders, where they differ from the hem's colours
# the state's two stripes on its white tickets (the website's state tabs use the same, app.css); white would not show there
STRIPES = {"CO": ("#bf0a30", "#ffd100"), "UT": ("#b30838", "#ffb71b"), "WY": ("#bf0a30", "#8fa3c7"),
           "MT": ("#ffd100", "#8fa3c7"), "CA": ("#b71234", "#00843d")}
INK = "#17213d"                                      # the lettering, on the site too
SHORT_NAMES = {"copper": "Copper", "arapahoe-basin": "A-Basin", "breckenridge": "Breck", "aspen-highlands": "Highlands",
               "palisades-tahoe": "Palisades", "mammoth": "Mammoth"}


def short_name(row: dict) -> str:
    return SHORT_NAMES.get(row["id"], row["name"])


def mix(colour: str, other: str, part: float) -> tuple[int, int, int]:
    """`colour` moved `part` of the way to `other` (both #rrggbb)."""
    a, b = ([int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in (colour, other))
    return tuple(round(x + (y - x) * part) for x, y in zip(a, b))


def shell(state: str) -> tuple[str, str, str, str]:
    return SHELLS.get(state, SHELLS["CO"])


def wall(rid: str) -> tuple[int, int, int]:
    """The colour of the side of a resort's mountain: its jacket, greyed."""
    return mix(shell(STATES.get(rid, "CO"))[0], "#8b96a8", .45)


def _band(rid: str) -> str:
    """The top of a ticket: the jacket's colour and the state's two stripes, as (style of the band, the stripe element)."""
    state = STATES.get(rid, "CO")
    upper, lower = STRIPES.get(state, STRIPES["CO"])
    return shell(state)[0], f'<div class="stripe"><i style="background:{upper}"></i><i style="background:{lower}"></i></div>'


# ---------- where the tickets hang ----------
def places(count: int) -> tuple[list[tuple[float, float, float]], int]:
    """([(middle x, middle y, clockwise degrees)] in rank order, ticket side).

    Tiered: one ticket to a step down the zipper, left, right, left, so none sit side by side and they need little tilt."""
    size = 190 if count < 4 else (170 if count == 4 else 186)
    heights = {1: [420], 2: [350, 480], 3: [345, 452, 560], 4: [315, 388, 498, 568]}.get(count) or [345 + n * 110 for n in range(count)]
    tilts, off = (16, 13, 9, 8), 96
    if count in SQUEEZED:
        size, first, step = SQUEEZED[count]
        heights, tilts, off = [first + n * step for n in range(count)], (8, 8, 8, 8), 100
    out = []
    for n, cy in enumerate(heights):
        side = -1 if n % 2 == 0 else 1
        out.append((HX + side * off, cy, -side * tilts[min(n, 3)]))
    return out, size


def corner(place: tuple, size: int, x: float, y: float) -> tuple[float, float]:
    """A point of the card (240 units, from its middle) on the page."""
    cx, cy, deg = place
    k, a = size / 240, math.radians(deg)
    return cx + k * (x * math.cos(a) - y * math.sin(a)), cy + k * (x * math.sin(a) + y * math.cos(a))


def page_height(count: int) -> int:
    """One frame when every ticket fits it, else as tall as the lowest corner needs."""
    spots, size = places(count)
    low = max(corner(p, size, x, y)[1] for p in spots for x in (-120, 120) for y in (-120, 120))
    return FRAME if low <= FRAME - 4 else math.ceil(low + 16)


# ---------- the pieces ----------
def _ticket(row: dict, place: tuple, size: int, top: int, art: bytes, day: date) -> str:
    """One card: the mountain, the number of open runs, a dot per open lift and a barcode with a bar per open run."""
    cx, cy, deg = place
    body, stripe = _band(row["id"])
    run, lift = row["runs"], row["lifts"]
    step = 214 / max(top, 1)
    bars = [colour for key, colour, _ in TIERS for _ in range(run[key])]
    code = "".join(f'<i style="width:{step:.3f}px"><b style="width:{step * (.72, .46, .62)[i % 3]:.2f}px;background:{c}"></b></i>'
                   for i, c in enumerate(bars))
    dots = "".join(f'<u style="background:{colour}"></u>' for key, colour, _ in TIERS for _ in range(lift[key]))
    name = short_name(row)
    font = 34 if len(name) < 11 else (29 if len(name) < 14 else 25)
    return (f'<div class="hung"><article data-id="{html.escape(row["id"])}" style="left:{cx:.1f}px;top:{cy:.1f}px;'
            f'transform:rotate({deg:.2f}deg) scale({size / 240:.4f}) translate(-120px,-120px)">'
            f'<div class="fold" style="background:{body}"><span>{day.strftime("%b").upper()} {day.day}</span></div>{stripe}'
            f'<div class="art"><h2 style="font-size:{font}px">{html.escape(name)}</h2>'
            f'<img src="data:image/png;base64,{base64.b64encode(art).decode("ascii")}"></div>'
            f'<div class="count"><b>{run["open"]}</b><em>{"run" if run["open"] == 1 else "runs"}<br>open</em>'
            f'<div class="lifts"><strong>{lift["open"]} {"lift" if lift["open"] == 1 else "lifts"}</strong><div>{dots}</div></div></div>'
            f'<div class="code">{code}</div></article></div>')


def _metal(d: str) -> str:
    """A thin wire: its shadow, a dark edge so one reads as lying over another, the steel."""
    return (f'<path d="{d}" fill="none" stroke="rgba(0,0,0,.18)" stroke-width="2.6" stroke-linecap="round" transform="translate(1.5,3)"/>'
            f'<path d="{d}" fill="none" stroke="{INK}" stroke-width="2.6" stroke-linecap="round"/>'
            f'<path d="{d}" fill="none" stroke="#dbe2e8" stroke-width="1.3" stroke-linecap="round"/>')


def _wicket(place: tuple, size: int, jitter: float) -> tuple[str, str, str]:
    """(the leg that runs behind the pull, the leg and bend that run over it, the two holes in the ticket)."""
    a, b = corner(place, size, -27, -107), corner(place, size, 27, -107)
    hx = HX + jitter

    def leg(start, end, bow):
        mx, my = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
        dx, dy = end[0] - start[0], end[1] - start[1]
        d = math.hypot(dx, dy)
        return f"Q{mx - dy / d * bow:.1f},{my + dx / d * bow:.1f} {end[0]:.1f},{end[1]:.1f}"

    enter, leave = (hx - 2.6, HY - 1), (hx + 2.6, HY + 1)
    behind = f"M{a[0]:.1f},{a[1]:.1f} " + leg(a, enter, 6)
    bend = HY - 13 - abs(jitter)
    front = (f"M{enter[0]:.1f},{enter[1]:.1f} C{hx - 4.5:.1f},{bend:.1f} {hx + 4.5:.1f},{bend:.1f} {leave[0]:.1f},{leave[1]:.1f} "
             + leg(leave, b, 6))
    holes = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.4" fill="#0b1532"/>' for x, y in (a, b))
    return behind, front, holes


def _crest(cx: int, cy: int, r: int) -> str:
    """The Colorado flag's C: a red ring open to the right, the gold disc filling it, on a white patch."""
    a = math.radians(38)

    def at(radius, sign):
        return f"{cx + radius * math.cos(a):.1f},{cy + sign * radius * math.sin(a):.1f}"

    ring = f"M{at(r, -1)} A{r},{r} 0 1 0 {at(r, 1)} L{at(r / 2, 1)} A{r / 2},{r / 2} 0 1 1 {at(r / 2, -1)} Z"
    return (f'<g class="crest"><circle cx="{cx}" cy="{cy}" r="{r + 7}" fill="#fff"/>'
            f'<circle cx="{cx}" cy="{cy}" r="{r / 2}" fill="#ffd100"/><path d="{ring}" fill="#bf0a30"/></g>')


def _pass_patch(cx: float, cy: float, w: int, h: int, name: str, turn: float, colour: str) -> str:
    """The pass's name on a patch, the flag patch's partner, lettered in the jacket's `colour`. Our own lettering: not the
    company's logo."""
    size = w * .37
    return (f'<g class="passpatch" transform="rotate({turn:.1f} {cx} {cy:.1f})">'
            f'<rect x="{cx - w / 2}" y="{cy - h / 2:.1f}" width="{w}" height="{h}" rx="4" fill="#fff"/>'
            f'<text x="{cx}" y="{cy + size * .36:.1f}" text-anchor="middle" font-family="Barlow" font-weight="800" '
            f'font-size="{size:.1f}" fill="{colour}">{html.escape(name.upper())}</text></g>')


def _jacket(height: int, state: str, hem: bool = True, patch: bool = True, pass_name: str = "") -> str:
    """A classic shell: flat body, a chest chevron that dips to the zipper, a hem, Colorado's patch and the pass's."""
    body, stripe, accent, piping = shell(state)
    upper, lower, edge = CHEST.get(state, (stripe, accent, piping))

    def band(top, thick, colour):                    # a V across the chest, its point on the zipper
        return f'<path d="M-10,{top} L270,{top + 62} L550,{top} L550,{top + thick} L270,{top + 62 + thick} L-10,{top + thick} Z" fill="{colour}"/>'

    foot = ""
    if hem:
        foot = (f'<rect y="{height - 21}" width="{W}" height="6" fill="{piping}"/>'
                f'<rect y="{height - 15}" width="{W}" height="15" fill="{accent}"/>')
    sewn = _crest(456, 212, 40) if patch and state == "CO" else ""
    if patch and pass_name:
        # across the zipper from the flag, inside the red and yellow stripes and lying along them, clear of the first ticket
        sewn += _pass_patch(58, 204 + 62 * (58 + 10) / 280, 72, 46, pass_name, math.degrees(math.atan2(62, 280)), body)
    return (f'<svg width="{W}" height="{height}" viewBox="0 0 {W} {height}"><rect width="{W}" height="{height}" fill="{body}"/>'
            f'{band(158, 3, edge)}{band(166, 44, upper)}{band(210, 32, lower)}{band(247, 3, edge)}{foot}{sewn}</svg>')


def _zipper(height: int, top: int = 100) -> str:
    teeth = "".join(f'<rect x="{262 if i % 2 == 0 else 270}" y="{top + 4 + i * 4.2:.1f}" width="8" height="3.2" rx="1" fill="#d7dde2"/>'
                    for i in range(int((height - top - 4) / 4.2) + 1))
    return (f'<rect x="256" y="{top}" width="28" height="{height}" fill="#0b1532"/>{teeth}'
            f'<path d="M250,{top} V{height} M290,{top} V{height}" stroke="#fff" stroke-width="1.2" stroke-dasharray="6 4" opacity=".55"/>')


def _pull() -> str:
    """The slider and its pull tab, ordinary size. Every wire goes through the one hole at the end of the tab."""
    tab = (f"M265.5,127 L274.5,127 L277.5,{HY + 6} C278,{HY + 12} 275,{HY + 15} 270,{HY + 15} C265,{HY + 15} 262,{HY + 12} 262.5,{HY + 6} Z "
           f"M270,{HY - 8} C266.6,{HY - 8} 265,{HY - 4} 265,{HY} C265,{HY + 5} 267,{HY + 7.5} 270,{HY + 7.5} "
           f"C273,{HY + 7.5} 275,{HY + 5} 275,{HY} C275,{HY - 4} 273.4,{HY - 8} 270,{HY - 8} Z")
    slider = "M258,108 L282,108 L280,132 C280,137 260,137 260,132 Z"
    return (f'<path d="{slider}" transform="translate(2,3)" fill="rgba(0,20,16,.35)"/>'
            f'<path d="{slider}" fill="#cdd5dc" stroke="#17213d" stroke-width="2" stroke-linejoin="round"/>'
            '<rect x="265" y="115" width="10" height="17" rx="4" fill="#9aa6b1" stroke="#17213d" stroke-width="1.6"/>'
            f'<path d="{tab}" transform="translate(2.5,4)" fill="rgba(0,20,16,.3)" fill-rule="evenodd"/>'
            f'<path d="{tab}" fill="#e9edf0" stroke="#17213d" stroke-width="1.8" fill-rule="evenodd" stroke-linejoin="round"/>'
            '<path d="M267.5,136 L266,160" stroke="#fff" stroke-width="1.6" stroke-linecap="round"/>')


_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{width:540px;overflow:hidden;position:relative;font-family:Barlow;font-weight:600;color:#17213d;-webkit-font-smoothing:antialiased}
svg{display:block;position:absolute;left:0;top:0;overflow:visible}
article{position:absolute;width:240px;height:240px;transform-origin:0 0;background:#fff;border-radius:6px;overflow:hidden;box-shadow:0 0 0 1px rgba(23,33,61,.25)}
.hung{position:absolute;left:0;top:0;width:0;height:0;filter:drop-shadow(0 6px 8px rgba(0,0,0,.28))}
div.sway{position:absolute;left:0;top:0;width:0;height:0;transform-origin:270px 171px}
.fold{height:28px;display:flex;align-items:center;padding:0 11px;font:800 18px Barlow;letter-spacing:.06em;color:#fff}
.stripe{height:5px}.stripe i{display:block;height:2.5px}
.art{position:relative;height:143px;background:linear-gradient(#fff 20%,#edf1f6)}
.art h2{position:relative;z-index:2}
.art img{display:block;position:relative;z-index:1;width:240px;height:118px;margin-top:-5px}
h2{height:36px;padding:0 11px;font:800 34px/38px Barlow;text-transform:uppercase;white-space:nowrap}
.count{display:flex;align-items:center;gap:6px;padding:0 12px;height:44px}
.count b{font:800 52px/1 Barlow}
.count em{font:800 16px/.95 Barlow;font-style:normal;text-transform:uppercase}
.lifts{margin-left:auto;text-align:right}
.lifts strong{display:block;font:800 21px/1 Barlow;text-transform:uppercase}
.lifts div{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:2px;width:120px;margin:3px 0 0 auto}
.lifts u{width:7px;height:7px;border-radius:50%}
.code{display:flex;height:20px;padding:0 13px}
.code i,.code b{display:block;height:100%}
header{position:absolute;left:0;top:0;width:540px;height:102px;padding:2px 19px 0;color:#fff;z-index:5}
.t{display:flex;justify-content:space-between;align-items:baseline}
h1{font:800 62px/62px Barlow;text-transform:uppercase;letter-spacing:.005em}
.t span{font:800 30px Barlow;text-transform:uppercase;color:#ffd23f}
.key{display:flex;gap:18px;font:800 19px Barlow;margin-top:2px}
.key i{display:inline-block;width:10px;height:19px;border:2px solid #fff;border-radius:2px;margin-right:6px;vertical-align:-4px}
footer{position:absolute;right:19px;top:66px;width:136px;text-align:right;line-height:1.25;font-size:10px;color:#cdd9f5}
"""


def _faces(fonts: list[tuple[str, int, str]]) -> str:
    """@font-face rules with the font files inline (`fonts`: (family, weight, base64 of a TTF))."""
    return "".join(f"@font-face{{font-family:'{family}';font-weight:{weight};src:url(data:font/ttf;base64,{data}) format('truetype')}}"
                   for family, weight, data in fonts)


# swings every ticket on the cover to where it is `t` seconds in, each on its own beat
SWAY_JS = f"""(t) => document.querySelectorAll('.sway').forEach((el) => {{
  const a = {SWAY_DEG} * Math.sin(2 * Math.PI * (t / {SWAY_S} + el.dataset.n * 0.29));
  if (el.tagName === 'g') el.setAttribute('transform', `rotate(${{a}} {HX} {HY})`); else el.style.transform = `rotate(${{a}}deg)`;
}})"""


def cover_html(ranked: list[dict], art: dict[str, bytes], fonts: list[tuple[str, int, str]],
               pass_name: str = "") -> tuple[str, str, int]:
    """(the whole jacket as one page, the title band alone, the page's height). `ranked` is most open first and `art` holds a PNG of
    each resort's mountain. The band is what stays put while a tall page scrolls under it. Nothing is asked of any outside host."""
    count, top = len(ranked), ranked[0]["runs"]["open"]
    state = STATES.get(ranked[0]["id"], "CO")        # one post, one state
    day = date.fromisoformat(ranked[0]["day"])
    spots, size = places(count)
    height = page_height(count)

    def svg(inner):
        return f'<svg width="{W}" height="{height}" viewBox="0 0 {W} {height}">{inner}</svg>'

    hung, over = "", ""
    for n in reversed(range(count)):                 # the ticket with the least open hangs at the back
        behind, front, holes = _wicket(spots[n], size, (n - (count - 1) / 2) * min(2.0, 9 / count))
        card = _ticket(ranked[n], spots[n], size, top, art[ranked[n]["id"]], day) + svg(holes + _metal(behind) + _metal(front))
        hung += f'<div class="sway" data-n="{n}">{card}</div>'           # a ticket swings with its wire, about the pull's hole
        over += f'<g class="sway" data-n="{n}">{_metal(front)}</g>'
    # the part of each near leg that crosses the pull is drawn again over it, so the wire is threaded through the hole
    threaded = svg(f'<defs><clipPath id="atpull"><rect x="220" y="100" width="100" height="{HY - 100 + 34}"/></clipPath></defs>'
                   f'<g clip-path="url(#atpull)">{over}</g>')
    key = "".join(f'<span><i style="background:{colour}"></i>{text}</span>' for _, colour, text in TIERS)
    head_line = f'<h1>Open on {html.escape(pass_name)}</h1>' if pass_name else "<h1>Open today</h1>"
    title = (f'<header><div class="t">{head_line}<span>{day.strftime("%a %b")} {day.day}</span></div><div class="key">{key}</div>'
             f'<footer>Resort status feeds. USGS<br>elevation, OpenStreetMap runs.</footer></header>')
    band = f'<div style="position:absolute;left:0;top:0;height:{HEAD}px;width:{W}px;overflow:hidden">{_jacket(HEAD, state, hem=False)}</div>'
    head = f'<!doctype html><html lang="en"><head><meta charset="utf-8"><style>{_faces(fonts)}{_CSS}'
    # no hem: the video carries on down the jacket from here, and the hem is at its foot
    page = (f'{head}body{{height:{height}px}}</style></head><body>{_jacket(height, state, hem=False, pass_name=pass_name)}{svg(_zipper(height))}{hung}'
            f'{svg(_pull())}{threaded}{band}{title}</body></html>')
    return page, f'{head}body{{height:{HEAD}px}}</style></head><body>{band}{title}</body></html>', height


# ---------- the mountain screens: a resort's ticket, enlarged, hanging on the same shell ----------
CREDIT = "\u00a9 OpenStreetMap contributors, USGS imagery, snow by elevation, 3DEP elevation, resort status"
# the foot of this ticket is greyscale, so that no colour there can be read as a run's difficulty (owner)
GREYS = {"already": "#bcbcbc", "sunday": "#6e6e6e", "yesterday": "#0d0d0d"}
# the video says only open, closed and expected (an outside reviewer found "scheduled" beside "on hold" confusing; owner's call)
EXPECTED = ("scheduled", "hold")                         # map statuses drawn as the one dashed "expected" line
EXPECTED_COLOUR = "#d6248f"                              # SCHED in static/js/terrain.js, if the page does not say
NEW_LIFT = "#d62828"                                     # the map's red, for lifts that opened in the windows
OPEN_LIFT = "#ee8f8f"                                    # light red: lifts that were already open (owner: grey read as black)
NEW_EDGE = "#0b1532"                                     # round the white flash under a newly opened run, so it reads on snow
CODE_W = 472                                             # the barcode's width on the enlarged ticket
_BIG = """
.fold.big{height:34px;font-size:23px;justify-content:space-between;padding:0 16px}
.stripe.big{height:8px}.stripe.big i{height:4px}
.sky{position:relative;height:412px}
.sky h2{font-size:66px;height:76px;line-height:80px;padding:0 18px}
.sky .sum{position:absolute;right:20px;top:14px;text-align:right;font:800 30px/1.05 Barlow}
.marks{display:flex;justify-content:center;white-space:nowrap;gap:16px;height:28px;padding-top:5px;font:800 18px/22px Barlow;color:#111}
.marks i{display:inline-block;width:28px;margin-right:6px;vertical-align:middle;border-top:5px dashed}
.marks i.solid{border-top-style:solid}
.marks i.flash{width:26px;height:11px;border:2px solid;border-radius:7px;background:#fff}
article svg{position:relative;margin:2px auto 0}
.src{font:600 8.5px Barlow;color:#8a93a8;text-align:center;padding-top:14px}
"""


def _page(fonts: list[tuple[str, int, str]], body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><style>{_faces(fonts)}{_CSS}{_BIG}body{{height:{FRAME}px}}</style>'
            f'</head><body>{body}</body></html>')


def _sheet(inner: str) -> str:
    return f'<svg width="{W}" height="{FRAME}" viewBox="0 0 {W} {FRAME}">{inner}</svg>'


def backdrop_html(fonts: list[tuple[str, int, str]], state: str = "CO", hem: bool = False) -> str:
    """The stretch of the jacket behind one mountain screen: the shell and its zipper. Only the last one reaches the `hem`."""
    return _page(fonts, _jacket(FRAME, state, hem=hem, patch=False) + _sheet(_zipper(FRAME, top=0)))


def bracketed_code(row: dict) -> str:
    """The barcode in greys, one bar per open run, oldest first, with a |____| bracket and its words under the runs opened since
    Sunday and under those opened since yesterday."""
    run, lift, labels = row["runs"], row["lifts"], row.get("labels") or {}
    bars = [key for key, _, _ in TIERS for _ in range(run[key])]
    step = CODE_W / max(len(bars), 1)
    out = "".join(f'<rect x="{i * step:.2f}" y="0" width="{step * (.72, .46, .62)[i % 3]:.2f}" height="26" fill="{GREYS[key]}"/>'
                  for i, key in enumerate(bars))

    def words(key):
        parts = [f'{n} {one if n == 1 else one + "s"}' for n, one in ((run[key], "run"), (lift[key], "lift")) if n]
        return f'{" and ".join(parts)} {labels.get(key) or "since " + ("yesterday" if key == "yesterday" else "Sunday")}' if parts else ""

    def bracket(key, start):
        x0, x1 = start * step + 1, (start + run[key]) * step - 1
        return (f'<path d="M{x0:.1f},29 V37 H{max(x1, x0 + 2):.1f} V29" fill="none" stroke="{GREYS[key]}" stroke-width="2.5"/>'
                if run[key] else "")

    def label(text, x, anchor):
        return (f'<text x="{x:.1f}" y="54" text-anchor="{anchor}" fill="#111" font-family="Barlow" font-weight="800" font-size="17">'
                f'{html.escape(text)}</text>') if text else ""

    new, week = words("yesterday"), words("sunday")
    out += bracket("sunday", run["already"]) + bracket("yesterday", run["already"] + run["sunday"])
    out += label(new, CODE_W, "end")
    if week:                                             # centred under its bracket, kept clear of the words to its right
        wide, taken = 7.4 * len(week), (7.4 * len(new) + 18) if new else 0
        middle = (run["already"] + run["sunday"] / 2) * step
        out += label(week, max(wide / 2, min(middle, CODE_W - taken - wide / 2)), "middle")
    return f'<svg width="{CODE_W}" height="58" viewBox="0 0 {CODE_W} 58">{out}</svg>'


def ticket_layers(row: dict, fonts: list[tuple[str, int, str]], statuses=(), colours: dict | None = None,
                  pass_name: str = "") -> tuple[str, str]:
    """(the ticket, the wicket and zipper pull over it) as two see-through pages; the 3D mountain goes between them. `statuses`
    are those on its map (expected gets a key) and `colours` the map's own colour for each, where the page says it."""
    body, stripe = _band(row["id"])
    # the sky behind the mountain: the jacket, very pale, so a snowy hill still stands out of it
    sky = "#%02x%02x%02x" % mix(body, "#ffffff", .80)
    pale = "#%02x%02x%02x" % mix(body, "#ffffff", .93)
    run, lift = row["runs"], row["lifts"]
    day = date.fromisoformat(row["day"])
    name = short_name(row)
    marks = ""
    if any(status in statuses for status in EXPECTED):
        colour = (colours or {}).get("scheduled") or EXPECTED_COLOUR
        marks += f'<span><i style="border-color:{html.escape(colour)}"></i>Expected to open</span>'
    if lift["already"] > 0:
        marks += f'<span><i class="solid" style="border-color:{OPEN_LIFT}"></i>Open lift</span>'
    if lift["yesterday"] + lift["sunday"]:
        marks += f'<span><i class="solid" style="border-color:{NEW_LIFT}"></i>New lift</span>'
    if run["yesterday"] + run["sunday"]:                 # the white flash on the map (scripts/make_daily_post.py)
        marks += f'<span><i class="flash" style="border-color:{NEW_EDGE}"></i>New run</span>'
    when = f"{html.escape(pass_name.upper())} PASS" if pass_name else "TODAY"
    total = (f'{run["open"]} {"RUN" if run["open"] == 1 else "RUNS"}<br>{lift["open"]} {"LIFT" if lift["open"] == 1 else "LIFTS"}<br>OPEN')
    ticket = (f'<article data-id="{html.escape(row["id"])}" style="left:14px;top:76px;width:512px;height:586px">'
              f'<div class="fold big" style="background:{body}"><span>{day.strftime("%a %b").upper()} {day.day}</span><span>{when}</span></div>'
              f'{stripe.replace("stripe", "stripe big")}<div class="sky" style="background:linear-gradient({pale},{sky})">'
              f'<h2 style="font-size:{66 if len(name) < 9 else 56}px">{html.escape(name)}</h2><div class="sum">{total}</div></div>'
              f'<div class="marks">{marks}</div>{bracketed_code(row)}'
              f'<div class="src">{CREDIT}</div></article>')
    a, b, hy = (214, 93), (326, 93), 39                  # the two holes in the ticket, and the pull's hole
    holes = "".join(f'<circle cx="{x}" cy="{y}" r="4.4" fill="#0b1532"/>' for x, y in (a, b))
    wire = (_metal(f"M{a[0]},{a[1]} Q{a[0] + 24},{hy + 6} 268,{hy}") + _metal(f"M272,{hy + 2} Q{b[0] - 22},{hy + 6} {b[0]},{b[1]}")
            + _metal(f"M268,{hy} C265,{hy - 15} 275,{hy - 15} 272,{hy + 2}"))
    patch = _crest(490, 36, 20) if STATES.get(row["id"], "CO") == "CO" else ""
    if pass_name:
        patch += _pass_patch(46, 36, 56, 36, pass_name, -5, shell(STATES.get(row["id"], "CO"))[0])
    over = f'<g transform="translate(0,{hy - HY})">{_pull()}</g>{holes}{wire}{patch}'
    return _page(fonts, ticket), _page(fonts, _sheet(over))
