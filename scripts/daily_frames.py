"""The daily video's moving picture, put together frame by frame: the cover, then each resort's ticket riding up the zipper with its
spinning mountain (scripts/make_daily_post.py). Needs pillow. The frames go straight to ffmpeg; none are written to disk."""
from __future__ import annotations

import math
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageFilter

W, H = 1080, 1350
SLIDE_S = 0.8                      # one ticket leaving and the next arriving
BOX_W, BOX_H = 1012, 672           # the mountain is sized to this, facing the front
MIDDLE_Y = 722                     # its middle then, in the ticket's sky
TOP, BOTTOM = 380, 1060            # the sky under the resort's name and over the legend: it never rises past TOP, and is cut at BOTTOM
SOLID = 40                         # alpha above this counts as mountain when measuring it
THREADS = 4


def ease(t: float) -> float:
    """0 to 1, gentle at both ends."""
    t = min(1.0, max(0.0, t))
    return t * t * t * (t * (t * 6 - 15) + 10)


def lap_index(i: int, lap: int) -> int:
    """Which frame of a resort's lap shows at `i` frames from the start of its turn on screen. Negative while its ticket is still
    arriving and past `lap` while it leaves: the lap is a loop, so the mountain never stops turning."""
    return i % lap


def fit(boxes: list[tuple[int, int, int, int]], size: tuple[int, int]) -> tuple[float, int, int, int]:
    """Where a resort's mountain goes: (scale, x, y, pixels cut off a side at its widest). `boxes` are the solid parts of the lap's
    frames (the first is the front) in the captured picture of `size`. One scale and one place for the whole lap, so nothing wobbles;
    the camera turns about the picture's middle, which is put in the middle of the video."""
    front = boxes[0]
    scale = min(BOX_W / (front[2] - front[0]), BOX_H / (front[3] - front[1]))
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


def cover_frames(cover: Path, band: Path | None, hold_s: float, roll_s: float, fps: int):
    """The cover: held still, or for one taller than a frame, resting, rolling down with its title pinned, and resting."""
    page = Image.open(cover).convert("RGB")
    if page.height <= H:
        for _ in range(round(hold_s * fps)):
            yield page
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


def timeline(cover, backdrop: Path, resorts: list[Resort], fps: int):
    """Every frame of the video in order. `cover` yields the cover's frames. Then each resort: its ticket comes up the zipper (the
    first as the cover fades to the bare shell), makes one full turn, and leaves by the top as the next arrives."""
    back = Image.open(backdrop).convert("RGB")
    last = back
    for last in cover:
        yield last
    slide = max(1, round(SLIDE_S * fps))
    with ThreadPoolExecutor(THREADS) as pool:
        for n, resort in enumerate(resorts):
            lap = len(resort.frames)
            before = resorts[n - 1] if n else None
            arriving = _layers(resort, [lap_index(i - slide, lap) for i in range(slide)], pool)
            leaving = _layers(before, [lap_index(i, len(before.frames)) for i in range(slide)], pool) if before else None
            for i, new in enumerate(arriving):
                p = ease((i + 1) / slide)
                rise = round((1 - p) * H)
                frame = back.copy() if before else Image.blend(last, back, p)
                if leaving:
                    old = next(leaving)
                    frame.paste(old, (0, rise - H), old)
                frame.paste(new, (0, rise), new)
                yield frame
            for layer in _layers(resort, [lap_index(i, lap) for i in range(lap)], pool):
                frame = back.copy()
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
