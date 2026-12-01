"""Generate labelled synthetic close-ups for the notch measurement benchmark."""

import argparse
import json
import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Tuple, Union

import cv2
import numpy as np


WIDTH = 560
HEIGHT = 672
LEVELS = (0, 20, 40, 60, 80)
SPLITS = {"development": 81741, "holdout": 295927}
POSITIVE_SCENARIOS = (
    "clean_backlight",
    "mottled_wafer",
    "polished_double_edge",
    "crossing_glare",
    "dust_defocus",
    "fixture_stripe",
    "low_contrast",
    "wide_shallow",
    "tilted_asymmetric",
)
NEGATIVE_SCENARIOS = ("straight_rim", "cropped_notch", "fixture_only", "saturated_field")


@dataclass(frozen=True)
class Geometry:
    """Analytic profile in coordinates along and perpendicular to the rim."""

    center_xy: Tuple[float, float]
    tilt: float
    direction: int
    depth: float
    upper_length: float
    lower_length: float
    power: float

    def point(self, along: float, normal: float) -> Tuple[float, float]:
        sine, cosine = math.sin(self.tilt), math.cos(self.tilt)
        normal *= self.direction
        return (self.center_xy[0] + along * sine + normal * cosine,
                self.center_xy[1] + along * cosine - normal * sine)

    def render_coordinates(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        yy, xx = np.mgrid[:HEIGHT, :WIDTH].astype(np.float32)
        x = xx - self.center_xy[0]
        y = yy - self.center_xy[1]
        sine, cosine = math.sin(self.tilt), math.cos(self.tilt)
        along = x * sine + y * cosine
        normal = self.direction * (x * cosine - y * sine)
        length = np.where(along < 0.0, self.upper_length, self.lower_length)
        position = np.minimum(np.abs(along) / length, 1.0)
        bump = self.depth * np.maximum(np.cos(position * (math.pi / 2.0)), 0.0) ** self.power
        return along, normal, normal - bump

    def truth(self) -> dict:
        widths = {}
        sections = []
        for percent in LEVELS:
            fraction = percent / 100.0
            scaled_along = (2.0 / math.pi) * math.acos(fraction ** (1.0 / self.power))
            upper = -self.upper_length * scaled_along
            lower = self.lower_length * scaled_along
            normal = self.depth * fraction
            widths[str(percent)] = lower - upper
            sections.append({"percent": percent, "upper_xy": self.point(upper, normal),
                             "lower_xy": self.point(lower, normal)})
        return {
            "direction": "right" if self.direction > 0 else "left",
            "depth_px": self.depth,
            "widths_px": widths,
            "tip_xy": self.point(0.0, self.depth),
            "sections": sections,
        }


def _geometry(rng: np.random.Generator, scenario: str, direction: int) -> Geometry:
    center = (float(rng.uniform(0.40, 0.60) * WIDTH), float(rng.uniform(0.44, 0.56) * HEIGHT))
    tilt = float(rng.uniform(-0.095, 0.095))
    depth = float(rng.uniform(0.085, 0.23) * WIDTH)
    upper = float(rng.uniform(0.22, 0.32) * HEIGHT)
    lower = upper * float(rng.uniform(0.86, 1.14))
    power = float(rng.uniform(1.40, 2.35))
    if scenario == "wide_shallow":
        depth = float(rng.uniform(0.032, 0.074) * WIDTH)
        upper = float(rng.uniform(0.26, 0.35) * HEIGHT)
        lower = float(rng.uniform(0.26, 0.33) * HEIGHT)
    elif scenario == "tilted_asymmetric":
        tilt = float(rng.uniform(0.12, 0.23)) * (-1 if rng.integers(2) else 1)
        upper = float(rng.uniform(0.20, 0.25) * HEIGHT)
        lower = float(rng.uniform(0.31, 0.37) * HEIGHT)
        if rng.integers(2):
            upper, lower = lower, upper
    return Geometry(center, tilt, direction, depth, upper, lower, power)


def _noise_field(rng: np.random.Generator, columns: int, rows: int) -> np.ndarray:
    small = rng.standard_normal((rows, columns), dtype=np.float32)
    return cv2.resize(small, (WIDTH, HEIGHT), interpolation=cv2.INTER_CUBIC)


def _zone(distance: np.ndarray, center: Union[float, np.ndarray], sigma: float) -> np.ndarray:
    return np.exp(-0.5 * ((distance - center) / sigma) ** 2)


def _dust(rng: np.random.Generator, count: int) -> np.ndarray:
    dust = np.zeros((HEIGHT, WIDTH), np.float32)
    for _ in range(count):
        point = (int(rng.integers(WIDTH)), int(rng.integers(HEIGHT)))
        axes = (int(rng.integers(1, 8)), int(rng.integers(1, 6)))
        cv2.ellipse(dust, point, axes, float(rng.uniform(0, 180)), 0, 360, float(rng.uniform(12, 88)), -1)
    return cv2.GaussianBlur(dust, (0, 0), 0.85)


def _optical_surface(rng: np.random.Generator, geometry: Geometry, scenario: str) -> np.ndarray:
    along, normal, distance = geometry.render_coordinates()
    drift = _noise_field(rng, 9, 11)
    texture = _noise_field(rng, 35, 43)
    brightness = float(rng.uniform(222, 252))
    bright = brightness + drift * 4.5 + texture * 1.2
    material = float(rng.uniform(63, 126)) + drift * 14.0 + texture * 4.0
    dark = float(rng.uniform(19, 53)) + drift * 4
    edge_thickness = float(rng.uniform(2.5, 6.5))
    brightness_recovery = np.ones_like(distance)
    optics = float(rng.uniform(0.65, 2.30))
    if scenario == "low_contrast":
        bright -= float(rng.uniform(18, 36))
        material += float(rng.uniform(56, 78))
        dark += float(rng.uniform(70, 91))
        edge_thickness = float(rng.uniform(1.4, 4.5))
        optics = float(rng.uniform(2.0, 4.4))

    if scenario in ("mottled_wafer", "polished_double_edge", "crossing_glare", "wide_shallow"):
        # Inboard texture can contain nearly white patches beside dark material.
        broad = _noise_field(rng, 11, 20)
        material += broad * 49.0 + np.maximum(0.0, broad - 0.25) * 44.0

    if scenario in ("polished_double_edge", "crossing_glare", "fixture_stripe", "straight_rim", "cropped_notch"):
        edge_thickness = float(rng.uniform(4.0, 13.0))
        stripe_width = float(rng.uniform(2.0, 7.0))
        stripe_center = edge_thickness + stripe_width + 4.0 * np.sin(along / 61.0 + rng.uniform(-3, 3))
        material += float(rng.uniform(125, 208)) * _zone(distance, stripe_center, stripe_width)
        material -= 47.0 * _zone(distance, stripe_center + 3.6 * stripe_width, stripe_width * 1.4)

    if scenario in ("crossing_glare", "low_contrast"):
        # A moving illumination band weakens a short portion of the true rim.
        glare_center = float(rng.uniform(-0.19, 0.19) * HEIGHT)
        glare_width = float(rng.uniform(0.022, 0.063) * HEIGHT)
        glare = _zone(along - normal * rng.uniform(-0.5, 0.5), glare_center, glare_width)
        dark += float(rng.uniform(46, 110)) * glare
        material += 61.0 * glare
        bright -= float(rng.uniform(10, 35)) * glare
        brightness_recovery -= float(rng.uniform(0.18, 0.45)) * glare

    if scenario in ("dust_defocus", "fixture_stripe", "fixture_only"):
        bright -= _dust(rng, int(rng.integers(75, 180)))
    if scenario == "dust_defocus":
        optics = float(rng.uniform(2.6, 5.4))

    if scenario in ("fixture_stripe", "fixture_only"):
        # A fixture stripe is nearly straight and never follows the U profile.
        fixture = -float(rng.uniform(0.12, 0.26) * WIDTH) + 9 * np.sin(along / 153.0 + rng.uniform(-2, 2))
        stripe = _zone(normal, fixture, float(rng.uniform(12.0, 25.0)))
        bright -= float(rng.uniform(138, 191)) * stripe
        bright += 25.0 * _zone(normal, fixture + 23.0, 3.0)

    opacity = np.clip(distance + 0.5, 0.0, 1.0)
    thickness = edge_thickness * (1.0 + 0.24 * np.sin(along / 56.0 + rng.uniform(-3, 3)))
    black_band = np.exp(-(np.maximum(distance, 0.0) / thickness) ** 2.1) * brightness_recovery
    material = material * (1.0 - black_band) + dark * black_band
    if scenario == "fixture_only":
        photo = bright
    elif scenario == "saturated_field":
        photo = np.minimum(255.0, bright + 57.0 + drift * 12.0)
    else:
        photo = bright * (1.0 - opacity) + material * opacity
    photo = cv2.GaussianBlur(photo, (0, 0), optics)
    photo += rng.standard_normal((HEIGHT, WIDTH), dtype=np.float32) * rng.uniform(0.7, 3.4)
    return np.clip(np.rint(photo), 0, 255).astype(np.uint8)


def _case(root: Path, split: str, scenario: str, index: int, scenario_index: int,
          expected_notch: bool) -> dict:
    seed = [SPLITS[split], scenario_index, index]
    rng = np.random.default_rng(np.random.SeedSequence(seed))
    # Every condition includes both mirrored orientations in each split.
    direction = 1 if (index + scenario_index + int(split == "holdout")) % 2 else -1
    geometry = _geometry(rng, scenario, direction)
    if scenario in ("straight_rim", "fixture_only", "saturated_field"):
        geometry = replace(geometry, depth=0.0)
    elif scenario == "cropped_notch":
        center_y = (0.12 if index % 2 else 0.88) * HEIGHT
        geometry = replace(geometry, center_xy=(geometry.center_xy[0], center_y))

    name = "{}_{:02d}".format(scenario, index + 1)
    relative = Path(split) / (name + ".png")
    rendered = _optical_surface(rng, geometry, scenario)
    ok, data = cv2.imencode(".png", rendered, [cv2.IMWRITE_PNG_COMPRESSION, 2])
    if not ok:
        raise OSError("Could not encode {}".format(relative))
    (root / relative).write_bytes(data.tobytes())
    truth = geometry.truth() if expected_notch else dict.fromkeys(
        ("direction", "depth_px", "widths_px", "tip_xy", "sections"))
    return {"id": split + "/" + name, "image": relative.as_posix(), "split": split, "scenario": scenario,
            "expected_notch": expected_notch, "seed": seed, **truth}


def generate(output: Path) -> dict:
    """Write 144 positive images, 16 controls and their labelled manifest."""
    cases = []
    for split in SPLITS:
        (output / split).mkdir(parents=True, exist_ok=True)
        for scenario_index, scenario in enumerate(POSITIVE_SCENARIOS + NEGATIVE_SCENARIOS):
            positive = scenario in POSITIVE_SCENARIOS
            for index in range(8 if positive else 2):
                cases.append(_case(output, split, scenario, index, scenario_index, positive))
    manifest = {"version": 1, "image_size": [WIDTH, HEIGHT], "units": "original_image_px", "levels": LEVELS,
                "cases": cases}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Output folder for images and manifest.json")
    args = parser.parse_args()
    manifest = generate(args.output)
    print("Wrote {} benchmark cases to {}".format(len(manifest["cases"]), args.output / "manifest.json"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
