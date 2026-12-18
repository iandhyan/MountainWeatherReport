"""Colours, widths and drawing order. One place, so the texture, the colour bodies and the legend agree."""

# drawing order, lowest first: a later layer covers an earlier one where they meet
LAYER_ORDER = ("unknown", "green", "blue", "black", "lift", "plate", "text")

LAYER_RGB = {
    "unknown": (125, 135, 145),
    "green": (47, 158, 84),
    "blue": (30, 96, 196),
    "black": (24, 24, 28),
    "lift": (200, 45, 45),
    "plate": (255, 255, 255),
    "text": (24, 24, 28),
}

# how far each layer stands above the terrain in the 3MF (mm). Text stands higher than its plate so it can be read by touch.
LAYER_RAISE_MM = {"unknown": 0.4, "green": 0.5, "blue": 0.5, "black": 0.5, "lift": 0.5, "plate": 0.8, "text": 1.1}
LAYER_NAME = {"unknown": "other runs", "green": "easy runs", "blue": "intermediate runs", "black": "advanced runs",
              "lift": "lifts", "plate": "label plates", "text": "label numbers"}

RUN_WIDTH_MM = {"unknown": 0.5, "green": 0.9, "blue": 0.9, "black": 1.0}
LIFT_WIDTH_MM = 0.6
LIFT_DASH_MM = (2.0, 1.0)            # on, off

DIFFICULTY_CLASS = {
    "easy": "green", "novice": "green",
    "intermediate": "blue",
    "advanced": "black", "expert": "black", "freeride": "black", "extreme": "black",
}

SNOW_RGB = (247, 249, 251)
SHADOW_RGB = (176, 192, 212)
PLAIN_RGB = (238, 241, 245)          # walls and the underside
INK_RGB = (36, 44, 56)

TEXT_CAP_MM = 2.6                    # height of a label's digits
PLATE_PAD_MM = 0.5
EM_PER_CAP = 1.0 / 0.72              # font size (em) for a given digit height
