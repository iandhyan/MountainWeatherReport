"""The daily video's moving picture, put together frame by frame: the cover, then down the jacket to each resort's ticket with its
spinning mountain, hopping in from alternate sides (scripts/make_daily_post.py). Needs pillow. The frames go straight to ffmpeg."""
from __future__ import annotations

import math
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageFilter

W, H = 1080, 1350
SLIDE_S = 0.8                      # one ticket leaving and the next arriving
SWING, TILT = 430, 11              # how far to the side a hopping ticket starts or leaves, in pixels, and how far it leans, in degrees
BOUNCE = 0.8                       # how far the arriving ticket winds up and overshoots
BOX_W, BOX_H = 1012, 672           # the mountain is sized to this, facing the front
MAX_CUT = 60                       # unless that runs further than this past a side at its widest: then sized to the widest angle
MIDDLE_Y = 722                     # its middle then, in the ticket's sky
TOP, BOTTOM = 380, 1060            # the sky under the resort's name and over the legend: it never rises past TOP, and is cut at BOTTOM
SOLID = 40                         # alpha above this counts as mountain when measuring it
THREADS = 4


def ease(t: float) -> float:
    """0 to 1, gentle at both ends."""
    t = min(1.0, max(0.0, t))
    return t * t * t * (t * (t * 6 - 15) + 10)


def hop(t: float) -> float:
    """0 to 1 for the arriving ticket: it draws back a little first, jumps, passes its place and settles."""
    t, c = min(1.0, max(0.0, t)), BOUNCE * 1.525
    if t < 0.5:
        return (2 * t) ** 2 * ((c + 1) * 2 * t - c) / 2
    return ((2 * t - 2) ** 2 * ((c + 1) * (2 * t - 2) + c) + 2) / 2


def lap_index(i: int, lap: int) -> int:
    """Which frame of a resort's lap shows at `i` frames from the start of its turn on screen. Negative while its ticket is still
    arriving and past `lap` while it leaves: the lap is a loop, so the mountain never stops turning."""
    return i % lap


def fit(boxes: list[tuple[int, int, int, int]], size: tuple[int, int]) -> tuple[float, int, int, int]:
    """Where a resort's mountain goes: (scale, x, y, pixels cut off a side at its widest). `boxes` are the solid parts of the lap's
    frames (the first is the front) in the captured picture of `size`. One scale and one place for the whole lap, so nothing wobbles;
    the camera turns about the picture's middle, which is put in the middle of the video. A long resort, far wider at some angle
    than facing the front, is made smaller until it runs no more than MAX_CUT past a side."""
    front, middle = boxes[0], size[0] / 2
    widest = max(max(middle - b[0], b[2] - middle) for b in boxes)
    scale = min(BOX_W / (front[2] - front[0]), BOX_H / (front[3] - front[1]), (W / 2 + MAX_CUT) / widest)
    x = round(W / 2 - scale * size[0] / 2)
    y = round(max(MIDDLE_Y - scale * (front[1] + front[3]) / 2, TOP - scale * min(b[1] for b in boxes)))
    cut = max(max(-(x + scale * b[0]), x + scale * b[2] - W) for b in boxes)
    return scale, x, y, max(0, round(cut))


def _solid(path: Path) -> tuple[tuple[int, int, int, int], tuple[int, int], int]:
    with Image.open(path) as im:
        alpha = im.convert("RGBA").getchannel("A")
    box = alpha.point(lambda a: 255 if a > SOLID else 0).getbbox()
    return box, alpha.size, alpha.getpixel((0, 0))


class Resort:
    """One resort's turn: its ticket, what hangs over it, and the captured frames of its lap."""

    def __init__(self, under: Path, over: Path, frames: list[Path]):
        self.under = Image.open(under).convert("RGBA")
        self.over = Image.open(over).convert("RGBA")
        self.frames = frames
        with ThreadPoolExecutor(THREADS) as pool:
            found = list(pool.map(_solid, frames))
        if any(box is None for box, _, _ in found):
            raise ValueError("a frame of the mountain is empty")
        if found[0][2]:
            raise ValueError("the map's background did not come out see-through")
        self.scale, self.x, self.y, self.cut = fit([box for box, _, _ in found], found[0][1])

    def layer(self, i: int) -> Image.Image:
        """The ticket with lap frame `i` on it, see-through round the edges: shadow, mountain, then the wicket."""
        with Image.open(self.frames[i]) as im:
            frame = im.convert("RGBA")
        box = frame.getbbox()
        part = frame.crop(box)
        part = part.resize((round(part.width * self.scale), round(part.height * self.scale)), Image.LANCZOS)
        mountain = Image.new("RGBA", (W, H))
        mountain.paste(part, (self.x + round(box[0] * self.scale), self.y + round(box[1] * self.scale)))
        shade = mountain.getchannel("A").reduce(4).filter(ImageFilter.GaussianBlur(3.5)).point(lambda a: a // 2).resize((W, H))
        shadow = Image.new("RGBA", (W, H), (0, 10, 30, 0))
        shadow.paste((0, 10, 30, 255), (0, 32), shade)
        for piece in (shadow, mountain):
            piece.paste((0, 0, 0, 0), (0, BOTTOM, W, H))               # the legend is never covered
        out = self.under.copy()
        for piece in (shadow, mountain, self.over):
            out.alpha_composite(piece)
        return out


def cover_frames(covers: list[Path], band: Path | None, hold_s: float, roll_s: float, fps: int):
    """The cover. One frame tall: its pictures (the tickets swaying) in turn. Taller: resting, rolling down with its title pinned,
    and resting."""
    page = Image.open(covers[0]).convert("RGB")
    if page.height <= H:
        for path in covers:
            yield Image.open(path).convert("RGB")
        return
    title = Image.open(band).convert("RGB")
    total = hold_s * 2 + roll_s
    for i in range(round(total * fps)):
        y = round((page.height - H) * (0.5 - 0.5 * math.cos(math.pi * min(1.0, max(0.0, (i / fps - hold_s) / roll_s)))))
        frame = page.crop((0, y, W, y + H))
        frame.paste(title, (0, 0))
        yield frame


def _layers(resort: Resort, indices: list[int], pool: ThreadPoolExecutor):
    for start in range(0, len(indices), THREADS * 4):                  # a few at a time: each is some 6 MB
        yield from pool.map(resort.layer, indices[start:start + THREADS * 4])


def _put(frame: Image.Image, layer: Image.Image, dx: float, dy: float, lean: float) -> None:
    """`layer` on `frame`, moved by (dx, dy) and turned `lean` degrees anticlockwise about its middle."""
    if abs(lean) > 0.05:
        layer = layer.rotate(lean, Image.BICUBIC, expand=True)
    frame.paste(layer, (round((W - layer.width) / 2 + dx), round((H - layer.height) / 2 + dy)), layer)


def timeline(cover, screens: tuple[Path, Path], resorts: list[Resort], fps: int):
    """Every frame of the video in order. `cover` yields the cover's frames; `screens` are a stretch of the jacket and its last one,
    with the hem. Then for each resort the view drops one screen down the jacket: the ticket above leaves upward to its own side,
    the next hops in from the other (left first, then right), and its mountain makes one full turn."""
    plain, foot = (Image.open(path).convert("RGB") for path in screens)
    here = plain
    for here in cover:
        yield here
    slide = max(1, round(SLIDE_S * fps))
    with ThreadPoolExecutor(THREADS) as pool:
        for n, resort in enumerate(resorts):
            lap = len(resort.frames)
            side = -1 if n % 2 == 0 else 1
            before = resorts[n - 1] if n else None
            above, here = here, foot if n == len(resorts) - 1 else plain
            arriving = _layers(resort, [lap_index(i - slide, lap) for i in range(slide)], pool)
            leaving = _layers(before, [lap_index(i, len(before.frames)) for i in range(slide)], pool) if before else None
            for i, new in enumerate(arriving):
                t = (i + 1) / slide
                down, jump = ease(t), hop(t)
                frame = Image.new("RGB", (W, H))
                frame.paste(above, (0, -round(down * H)))
                frame.paste(here, (0, H - round(down * H)))
                if leaving:
                    _put(frame, next(leaving), -side * SWING * down, -down * H, -side * TILT * down)
                _put(frame, new, side * SWING * (1 - jump), (1 - jump) * H, side * TILT * (1 - jump))
                yield frame
            for layer in _layers(resort, [lap_index(i, lap) for i in range(lap)], pool):
                frame = here.copy()
                frame.paste(layer, (0, 0), layer)
                yield frame


def encode_cmd(ffmpeg: str, fps: int, out: str) -> list[str]:
    """Raw frames on standard input -> H.264 every platform plays."""
    return [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
            "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out]


def encode(ffmpeg: str, frames, fps: int, out: str) -> int:
    """Write the frames as one MP4. Returns how many."""
    proc = subprocess.Popen(encode_cmd(ffmpeg, fps, out), stdin=subprocess.PIPE)
    count = 0
    try:
        for frame in frames:
            proc.stdin.write(frame.tobytes())
            count += 1
    finally:
        proc.stdin.close()
        code = proc.wait()
    if code:
        raise RuntimeError(f"ffmpeg stopped with code {code}")
    return count
