"""Measure the width of a side-facing U notch in a close-up image."""

import csv
import math
import os
import re
import zipfile
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterator, Optional, Tuple, Union

import cv2
import numpy as np


Point = Tuple[float, float]
PathInput = Union[str, os.PathLike]
PERCENTAGES = (0, 20, 40, 60, 80, 100)
EDGE_MODES = ("exterior", "inner", "strongest", "white_background")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}
DEFAULT_EXTENSIONS = tuple(sorted(IMAGE_SUFFIXES))


class NotchMeasurementError(ValueError):
    """The input did not contain a usable, complete notch in the expected ROI."""


@dataclass(frozen=True)
class NotchSection:
    percent: int
    depth_px: float
    width_px: float
    upper_xy: Point
    lower_xy: Point


@dataclass(frozen=True)
class NotchMeasurement:
    depth_px: float
    direction: str
    base_at_tip_xy: Point
    tip_xy: Point
    sections: Tuple[NotchSection, ...]

    @property
    def widths_px(self) -> Dict[int, float]:
        """Map each measured depth percentage to its width in input pixels."""
        return {section.percent: section.width_px for section in self.sections}

    def widths_um(self, um_per_pixel: float) -> Dict[int, float]:
        """Map each measured depth percentage to its calibrated width in um."""
        _validate_um_per_pixel(um_per_pixel)
        return {section.percent: section.width_px * um_per_pixel for section in self.sections}


@dataclass(frozen=True)
class ImageResult:
    image: str
    measurement: Optional[NotchMeasurement] = None
    overlay_path: Optional[Path] = None
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.measurement is not None


@dataclass(frozen=True)
class BatchResult:
    csv_path: Path
    overlays_dir: Optional[Path]
    images: Tuple[ImageResult, ...]

    @property
    def total(self) -> int:
        return len(self.images)

    @property
    def succeeded(self) -> int:
        return sum(image.ok for image in self.images)

    @property
    def failed(self) -> int:
        return self.total - self.succeeded


@dataclass(frozen=True)
class MeasurementOptions:
    depth_percentages: Tuple[int, ...] = PERCENTAGES
    roi: Optional[Tuple[int, int, int, int]] = None
    search_x_fraction: Tuple[float, float] = (0.05, 0.95)
    rim_fraction: float = 0.10
    min_depth_fraction: float = 0.035
    background_white_min: int = 245
    outline_dark_max: int = 170

    def __post_init__(self) -> None:
        levels = self.depth_percentages
        if (not isinstance(levels, (tuple, list)) or not levels
                or any(type(level) is not int or not 0 <= level <= 100 for level in levels)
                or len(set(levels)) != len(levels) or not any(0 < level < 100 for level in levels)):
            raise ValueError("depth_percentages must contain unique integers in 0..100 and at least one interior level")
        object.__setattr__(self, "depth_percentages", tuple(sorted(levels)))

        if self.roi is not None:
            roi = self.roi
            if (not isinstance(roi, (tuple, list)) or len(roi) != 4
                    or any(type(value) is not int for value in roi)
                    or min(roi[:2]) < 0 or min(roi[2:]) < 64):
                raise ValueError("roi must be null or [x, y, width, height] with width and height >= 64 px")
            object.__setattr__(self, "roi", tuple(roi))

        search = self.search_x_fraction
        if (not isinstance(search, (tuple, list)) or len(search) != 2
                or any(type(value) not in (int, float) for value in search)
                or not 0.0 <= search[0] < search[1] <= 1.0 or search[1] - search[0] < 0.15):
            raise ValueError("search_x_fraction must be [left, right] within 0..1 and at least 0.15 wide")
        object.__setattr__(self, "search_x_fraction", tuple(search))

        for name, low, high in (("rim_fraction", 0.04, 0.20), ("min_depth_fraction", 0.005, 0.4)):
            value = getattr(self, name)
            if type(value) not in (int, float) or not low <= value <= high:
                raise ValueError("{} must be between {} and {}".format(name, low, high))
        if (type(self.outline_dark_max) is not int or type(self.background_white_min) is not int
                or not 0 <= self.outline_dark_max < self.background_white_min <= 255):
            raise ValueError("Require 0 <= outline_dark_max < background_white_min <= 255")


DEFAULT_OPTIONS = MeasurementOptions()


@dataclass(frozen=True)
class _Trace:
    x: np.ndarray
    polarity: int
    mid_rim_x: float
    direction: int
    depth: float
    tip_index: int
    score: float


def _to_gray(image: np.ndarray, *, absolute_white: bool = False) -> np.ndarray:
    if not isinstance(image, np.ndarray) or image.ndim not in (2, 3) or image.size == 0:
        raise NotchMeasurementError("Expected a non-empty grayscale, BGR or BGRA image")
    if image.dtype not in (np.uint8, np.uint16):
        raise NotchMeasurementError("Expected a uint8 or uint16 image")
    if image.ndim == 3:
        if image.shape[2] == 1:
            image = image[:, :, 0]
        elif image.shape[2] in (3, 4):
            color_code = cv2.COLOR_BGR2GRAY if image.shape[2] == 3 else cv2.COLOR_BGRA2GRAY
            image = cv2.cvtColor(image, color_code)
        else:
            raise NotchMeasurementError("Expected a grayscale, BGR or BGRA image")
    if min(image.shape) < 64:
        raise NotchMeasurementError("Image must be at least 64 x 64 pixels")
    if image.dtype == np.uint16:
        if absolute_white:
            return image.astype(np.float32) / 257.0
        low, high = np.percentile(image[::4, ::4], [1, 99])
        if high <= low:
            low, high = int(image.min()), int(image.max())
        if high <= low:
            raise NotchMeasurementError("Image has no visible edge contrast")
        image = np.clip((image.astype(np.float32) - low) * (255.0 / (high - low)), 0, 255)
    return image.astype(np.float32, copy=False)


def _rim_line(y: np.ndarray, x: np.ndarray, rim_fraction: float) -> Tuple[float, float, float]:
    count = max(4, round(y.size * rim_fraction))
    rim_indices = np.r_[0:count, y.size - count:y.size]
    rim_y = y[rim_indices]
    rim_x = x[rim_indices]
    keep = np.ones(rim_y.size, dtype=bool)
    for _ in range(3):
        slope, intercept = np.polyfit(rim_y[keep], rim_x[keep], 1)
        error = rim_x - (slope * rim_y + intercept)
        median = np.median(error)
        deviation = np.abs(error - median)
        keep = deviation <= max(0.8, 3.5 * np.median(deviation))
    return float(slope), float(intercept), float(np.percentile(np.abs(error), 80))


def _exterior_masks(gray: np.ndarray, options: MeasurementOptions,
                    binary: bool = False) -> Tuple[np.ndarray, np.ndarray]:
    if binary:
        return gray == 255, gray == 0
    return gray >= options.background_white_min, gray <= options.outline_dark_max


def _side_exterior_masks(bright: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    height, width = bright.shape
    count, labels = cv2.connectedComponents(bright.astype(np.uint8), connectivity=8)
    # An exterior can touch the frame in several pieces. Tiny touches from glare
    # and isolated bright pixels do not establish the outside of the wafer.
    side = []
    for column in (0, width - 1):
        touches = np.bincount(labels[:, column], minlength=count)
        keep = touches >= max(3, round(height * 0.03))
        keep[0] = False
        side.append(keep[labels])
    return side[0], side[1]


def _exterior_boundary(gray: np.ndarray, dark: np.ndarray, exterior: np.ndarray,
                       direction: int, options: MeasurementOptions, binary: bool) -> Optional[_Trace]:
    height, width = gray.shape
    y = np.arange(height)
    if direction < 0:
        gray, dark, exterior = gray[:, ::-1], dark[:, ::-1], exterior[:, ::-1]
    if np.mean(exterior[:, 0]) < 0.50:
        return None

    # Stay on the first stable dark rim when scanning from the open side.
    # Internal white reflections can also be connected around the ends of the rim.
    run = min(4, max(2, round(width * 0.0015)))
    sustained = cv2.erode(dark.astype(np.uint8), np.ones((1, run), np.uint8), anchor=(0, 0),
                          borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
    nearby = cv2.dilate(dark.astype(np.uint8), np.ones((1, 3), np.uint8)).astype(bool)
    sustained[1:-1] |= dark[1:-1] & nearby[:-2] & nearby[2:]
    first = np.argmax(sustained, axis=1)
    valid = sustained[y, first] & (first > 0)
    # A diffuse gray halo can separate the near-white field and black rim.
    margin = max(3, round(width * 0.23))
    preceding = np.arange(width)[None, :] < first[:, None]
    last_bright = width - 1 - np.argmax((exterior & preceding)[:, ::-1], axis=1)
    valid &= (last_bright < first) & (first - last_bright <= margin)

    if binary:
        oriented_x = first - 0.5
    else:
        # Locate the steepest white→dark transition just before the sustained
        # run. The search ends at the first dark sample, before any inner stripe.
        span = max(3, round(width * 0.009))
        left = np.clip(first[:, None] + np.arange(-span, 0)[None, :], 0, width - 2)
        jumps = gray[y[:, None], left] - gray[y[:, None], left + 1]
        oriented_x = left[y, np.argmax(jumps, axis=1)] + 0.5
    x = oriented_x if direction == 1 else width - 1 - oriented_x
    left, right = options.search_x_fraction
    valid &= (x >= left * width) & (x <= right * width)

    # Reject short-lived excursions from dust and thin horizontal glare. Fill
    # only short gaps so a missing wall cannot become an invented measurement.
    good = y[valid]
    if good.size < 0.8 * height:
        return None
    rough = np.interp(y, good, x[valid]).astype(np.float32)
    delta = np.diff(rough)
    jumps = np.flatnonzero(np.abs(delta) > max(3.5, 0.012 * width))
    for start, end in zip(jumps[:-1], jumps[1:]):
        if (end - start <= 0.45 * height and direction * delta[start] > 0 > direction * delta[end]
                and min(abs(delta[start]), abs(delta[end])) >= 0.45 * max(abs(delta[start]), abs(delta[end]))):
            valid[start + 1:end + 1] = False
    reduced_height = min(height, 500)
    reduced = np.interp(np.linspace(0, height - 1, reduced_height), y, rough).astype(np.float32)
    median = cv2.medianBlur(reduced[:, None], 5)[:, 0]
    expected = np.interp(y, np.linspace(0, height - 1, reduced_height), median)
    valid &= np.abs(x - expected) <= max(2.5, 0.012 * width)
    good = y[valid]
    if good.size < 0.8 * height or np.max(np.diff(np.r_[-1, good, height])) > max(5, round(0.06 * height)):
        return None
    x = np.interp(y, good, x[valid])
    if not binary:
        x = cv2.GaussianBlur(x[:, None], (1, 0), 0, sigmaY=max(1.0, height * 0.002))[:, 0]

    slope, intercept, error = _rim_line(y, x, options.rim_fraction)
    norm = math.hypot(1, slope)
    depth = direction * (x - intercept - slope * y) / norm
    tip = int(np.argmax(depth))
    inward = float(depth[tip])
    outward = float(-np.percentile(depth, 3))
    rim_count = max(4, round(height * options.rim_fraction))
    if (not 0.18 * height <= tip <= 0.82 * height
            or inward < max(width * options.min_depth_fraction, error * 12)
            or inward < 2.5 * outward
            or np.count_nonzero(depth > 0.35 * inward) < 0.12 * height
            or np.median(np.abs(depth[:rim_count])) > 0.07 * inward
            or np.median(np.abs(depth[-rim_count:])) > 0.07 * inward):
        return None
    score = inward / (1 + error / max(1.0, 0.04 * inward))
    return _Trace(x, -direction, float(intercept + slope * (height - 1) / 2),
                  direction, inward, tip, score)


def _exterior_trace(gray: np.ndarray, dark: np.ndarray, exteriors: Tuple[np.ndarray, np.ndarray],
                    options: MeasurementOptions, binary: bool = False) -> _Trace:
    candidates = [_exterior_boundary(gray, dark, exterior, direction, options, binary)
                  for direction, exterior in zip((1, -1), exteriors)]
    valid = [candidate for candidate in candidates if candidate is not None]
    if not valid:
        raise NotchMeasurementError("No complete inward notch on a connected white exterior")
    return max(valid, key=lambda candidate: candidate.score)


def _track_to_middle(reward: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Accumulate edge evidence with a bounded horizontal move per row."""
    rows, cols = reward.shape
    offsets = np.arange(-6, 7)
    source = np.arange(cols)[None, :] + offsets[:, None]
    valid = (0 <= source) & (source < cols)
    source = np.clip(source, 0, cols - 1)
    penalty = 0.08 * np.abs(offsets[:, None]) + 0.025 * offsets[:, None] ** 2
    penalty = np.where(valid, penalty, np.inf).astype(np.float32)
    parent = np.empty((rows, cols), np.int32)
    x = np.arange(cols)
    total = reward[0]
    for row in range(1, rows):
        scores = total[source] - penalty
        best = np.argmax(scores, axis=0)
        parent[row] = source[best, x]
        total = reward[row] + scores[best, x]
    return total, parent


def _backtrack(parent: np.ndarray, x_mid: int) -> np.ndarray:
    x = np.empty(parent.shape[0], np.int32)
    x[-1] = x_mid
    for row in range(x.size - 1, 0, -1):
        x[row - 1] = parent[row, x[row]]
    return x


def _white_edge_evidence(gray: np.ndarray) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Score a broad, bright cavity next to a dark outline on either side."""
    bright_reference = float(np.percentile(gray[::3, ::3], 94))
    if bright_reference < 165:
        return None

    bright_floor = max(137.0, bright_reference - 57.0)
    near = cv2.blur(gray, (5, 3))
    far = cv2.blur(gray, (17, 5))
    dark = cv2.erode(gray, np.ones((1, 7), np.uint8))
    cols = np.arange(gray.shape[1])

    def offset(src: np.ndarray, dx: int) -> np.ndarray:
        return src[:, np.clip(cols + dx, 0, cols.size - 1)]

    scores = []
    for polarity in (-1, 1):
        white_near = offset(near, polarity * 5)
        white_far = offset(far, polarity * 15)
        black_edge = offset(dark, -polarity * 5)
        white_support = np.clip((np.minimum(white_near, white_far) - bright_floor) / 35.0, 0, 1)
        contrast_support = np.clip((white_near - black_edge - 9.0) / 43.0, 0, 1)
        scores.append(white_support * contrast_support)
    return scores[0], scores[1]


def _choose_trace(gradient: np.ndarray, rows: np.ndarray, edge: str, options: MeasurementOptions,
                  white_evidence: Optional[Tuple[np.ndarray, np.ndarray]] = None) -> _Trace:
    height, width = gradient.shape
    left, right = (round(width * limit) for limit in options.search_x_fraction)
    middle = len(rows) // 2
    traces = []
    for index, polarity in enumerate((-1, 1)):
        strength = np.maximum(0.0, polarity * gradient[rows, left:right])
        reward = np.minimum(3.0, np.log1p(strength / 1.5))
        evidence = None if white_evidence is None else white_evidence[index]
        if evidence is not None:
            reward *= 0.24 + 1.16 * evidence[rows, left:right]
        forward, upper = _track_to_middle(reward[:middle + 1])
        backward, lower = _track_to_middle(reward[:middle - 1:-1])
        middle_strength = strength[middle]
        peaks = np.flatnonzero(
            (middle_strength[1:-1] >= middle_strength[:-2])
            & (middle_strength[1:-1] > middle_strength[2:])
            & (middle_strength[1:-1] >= 0.65)
        ) + 1
        combined = forward + backward - reward[middle]
        if evidence is not None:
            # A glare crossing the middle can erase its local gradient peak.
            supported_peaks = np.flatnonzero((combined[1:-1] >= combined[:-2])
                                             & (combined[1:-1] > combined[2:])) + 1
            peaks = np.union1d(peaks, supported_peaks)
        for seed in peaks[np.argsort(combined[peaks])[-36:]]:
            path = np.r_[_backtrack(upper, seed), _backtrack(lower, seed)[-2::-1]]
            x = cv2.GaussianBlur((path + left).astype(np.float64)[:, None], (1, 0), 0, sigmaY=1.5)[:, 0]
            slope, intercept, rim_error = _rim_line(rows, x, options.rim_fraction)
            if abs(slope) > 0.40 or rim_error > max(1.2, 0.012 * width):
                continue
            signed = x - (slope * rows + intercept)
            tip = int(np.argmax(np.abs(signed)))
            if not 0.22 * height <= rows[tip] <= 0.78 * height:
                continue
            direction = 1 if signed[tip] > 0 else -1
            if evidence is not None and direction != -polarity:
                continue
            intrusion = direction * signed
            depth = float(intrusion[tip])
            if depth < max(3.0, width * options.min_depth_fraction, rim_error * 6.0):
                continue
            high = intrusion >= depth * 0.20
            start = tip - np.count_nonzero(np.logical_and.accumulate(high[:tip][::-1]))
            end = tip + np.count_nonzero(np.logical_and.accumulate(high[tip + 1:]))
            if not (0 < start < tip < end < len(rows) - 1):
                continue
            if not 0.18 * height <= rows[end] - rows[start] <= 0.92 * height:
                continue
            sample_strength = polarity * gradient[rows, np.rint(x).astype(np.int32)]
            cavity_strength = np.maximum(0.0, sample_strength[start:end + 1])
            nominal_strength = float(np.median(cavity_strength))
            window = max(5, len(rows) // 25)
            local_strength = np.convolve(cavity_strength, np.full(window, 1.0 / window), mode="valid")
            if evidence is None:
                supported_strength = float(local_strength.min())
                minimum_strength = max(0.6, 0.24 * nominal_strength)
            else:
                supported_strength = float(np.percentile(local_strength, 18))
                minimum_strength = max(0.24, 0.09 * nominal_strength)
            if nominal_strength < 0.85 or supported_strength < minimum_strength:
                continue
            inner = intrusion >= depth * 0.80
            inner_span = np.count_nonzero(np.logical_and.accumulate(inner[:tip][::-1]))
            inner_span += np.count_nonzero(np.logical_and.accumulate(inner[tip + 1:]))
            if inner_span < 0.34 * (end - start):
                continue
            outside = np.r_[intrusion[:start], intrusion[end + 1:]]
            if np.max(np.abs(outside)) > depth * 0.50:
                continue
            expected = np.r_[np.maximum.accumulate(intrusion[:tip + 1]), np.maximum.accumulate(intrusion[:tip:-1])[::-1]]
            tolerance = 0.08 if evidence is None else 0.12
            if np.percentile(expected[start:end + 1] - intrusion[start:end + 1], 90) > depth * tolerance:
                continue
            broad = cv2.GaussianBlur(intrusion[:, None], (1, 0), 0, sigmaY=max(2.0, len(rows) * 0.012))[:, 0]
            peak_excess = float(np.max(intrusion - broad)) / depth
            score = float(combined[seed] / len(rows))
            strength_consistency = min(1.0, supported_strength / (0.65 * nominal_strength))
            score *= (depth / width) ** 0.30 * strength_consistency
            score /= (1.0 + 0.22 * rim_error) * (1.0 + 4.5 * peak_excess)
            if evidence is not None:
                trace_evidence = evidence[rows, np.rint(x).astype(np.int32)]
                cavity_evidence = trace_evidence[start:end + 1]
                flank_evidence = np.r_[trace_evidence[:start], trace_evidence[end + 1:]]
                support = float(np.mean(cavity_evidence))
                if support < 0.35 or np.mean(cavity_evidence > 0.25) < 0.65 or np.median(flank_evidence) < 0.25:
                    continue
                score *= support
            traces.append(_Trace(x, polarity, slope * rows[middle] + intercept, direction, depth, tip, score))
    if not traces:
        raise NotchMeasurementError("Could not trace one complete U notch and both rim flanks")

    best = max(traces, key=lambda trace: trace.score)
    if edge == "strongest" or white_evidence is not None:
        return best

    # Paired contrast edges must follow the same bend without crossing each other.
    radius = round(len(rows) * 0.13)
    central = slice(best.tip_index - radius, best.tip_index + radius + 1)
    paired = []
    for trace in traces:
        baseline_gap = best.direction * (best.mid_rim_x - trace.mid_rim_x)
        if (trace.direction != best.direction or trace.polarity == best.polarity
                or trace.score < best.score * 0.34
                or abs(trace.tip_index - best.tip_index) > len(rows) * 0.08
                or not 0.77 * best.depth <= trace.depth <= 1.27 * best.depth
                or not width * 0.006 <= baseline_gap <= width * 0.12):
            continue
        gap = best.direction * (best.x[central] - trace.x[central])
        close, far = np.percentile(gap, [10, 90])
        if close >= width * 0.003 and far - close <= max(width * 0.02, baseline_gap * 0.45):
            paired.append(trace)
    return max(paired, key=lambda trace: trace.score, default=best)


def _bridge_weak_edge(x: np.ndarray, strength: np.ndarray) -> np.ndarray:
    """Interpolate short weak runs only when both neighboring edges are visible."""
    signal = cv2.GaussianBlur(strength[:, None], (1, 0), 0, sigmaY=max(1.0, x.size * 0.004))[:, 0]
    weak = signal < max(0.25, float(np.median(signal)) * 0.30)
    boundaries = np.flatnonzero(np.diff(np.r_[False, weak, False]))
    window = max(4, round(x.size * 0.018))
    repaired = x.copy()
    for start, end in zip(boundaries[::2], boundaries[1::2]):
        if not 3 <= end - start <= x.size * 0.13 or start < window or end + window > x.size:
            continue
        if np.any(weak[start - window:start]) or np.any(weak[end:end + window]):
            continue
        left_slope = float(np.median(np.diff(x[start - window:start])))
        right_slope = float(np.median(np.diff(x[end:end + window])))
        if max(abs(left_slope), abs(right_slope)) > 1.5:
            continue
        span = end - start + 1
        t = np.arange(1, span) / span
        blend = t * t * (3 - 2 * t)
        repaired[start:end] = ((1 - blend) * x[start - 1] + blend * x[end]
                                + span * t * (1 - t) * ((1 - t) * left_slope - t * right_slope))
    return repaired


def _refine_trace(gray: np.ndarray, trace: _Trace, rows: np.ndarray, reduced_shape: Tuple[int, int],
                  *, bridge_gaps: bool = False) -> np.ndarray:
    """Refine that same signed optical edge in a narrow band at native resolution."""
    height, width = gray.shape
    sy = height / reduced_shape[0]
    sx = width / reduced_shape[1]
    native_rows = np.arange(height)
    expected = (np.interp((native_rows + 0.5) / sy - 0.5, rows, trace.x) + 0.5) * sx - 0.5
    radius = int(math.ceil(3.0 * sx + 2.0))
    strip_x = np.rint(expected).astype(np.int32)[:, None] + np.arange(-radius, radius + 1)
    strip_x = np.clip(strip_x, 1, width - 2)
    blurred = cv2.GaussianBlur(gray, (0, 0), max(0.8, 0.48 * sx), sigmaY=max(0.8, 0.45 * sy))
    yy = native_rows[:, None]
    response = trace.polarity * (blurred[yy, strip_x + 1] - blurred[yy, strip_x - 1]) / 2.0
    distance = np.abs(strip_x - expected[:, None])
    score = response - distance * (0.055 * np.max(response, axis=1)[:, None] + 0.035) / sx
    picked = np.clip(np.argmax(score, axis=1), 1, strip_x.shape[1] - 2)
    a, b, c = response[native_rows, picked - 1], response[native_rows, picked], response[native_rows, picked + 1]
    curvature = a - 2.0 * b + c
    offset = np.divide(0.5 * (a - c), curvature, out=np.zeros_like(a), where=curvature < -0.001)
    refined = strip_x[native_rows, picked] + np.clip(offset, -0.5, 0.5)
    refined = np.where(b > 0.12, refined, expected)
    if bridge_gaps:
        picked_x = strip_x[native_rows, picked]
        above = blurred[np.maximum(0, native_rows - 1), picked_x]
        below = blurred[np.minimum(height - 1, native_rows + 1), picked_x]
        vertical_change = 0.5 * np.abs(below - above)
        signal = np.maximum(0.0, b) * np.clip(np.abs(b) / (vertical_change + 0.3), 0.35, 1)
        refined = _bridge_weak_edge(refined, signal)
    return cv2.GaussianBlur(refined[:, None], (1, 0), 0, sigmaY=max(1.0, height * 0.003))[:, 0]


def _crossing(depth: np.ndarray, along: np.ndarray, index: int, adjacent: int, level: float) -> float:
    fraction = (level - depth[adjacent]) / (depth[index] - depth[adjacent])
    return float(along[adjacent] + fraction * (along[index] - along[adjacent]))


def _estimate_arm_shoulder(along: np.ndarray, depth: np.ndarray, inside: float,
                           near: float, tip_depth: float, fallback_level: float,
                           side: int) -> float:
    arm_length = side * (inside - near)
    if arm_length < 20.0:
        return near

    position = side * (along - near) / arm_length
    change = depth / tip_depth
    outside = (position >= -0.42) & (position <= -0.20)
    if np.count_nonzero(outside) < 8:
        return near
    baseline = float(np.median(change[outside]))
    noise = float(1.4826 * np.median(np.abs(change[outside] - baseline)))
    if abs(baseline) > 0.045 or noise > 0.025:
        return near

    inside_indices = np.flatnonzero((position >= 0.03) & (position <= 0.50) & (change >= 0.24))
    if not inside_indices.size:
        return near
    limit = float(np.min(position[inside_indices]))
    if limit < 0.055:
        return near
    fit = (position >= -0.30) & (position <= limit)
    x, y = position[fit], change[fit] - baseline
    if x.size < 16:
        return near
    # Cap the fit size for equivalent work at different sensor resolutions.
    stride = max(1, x.size // 110)
    x, y = x[::stride], y[::stride]
    positions = np.linspace(-0.24, 0.035, 56)
    powers = np.linspace(0.8, 3.0, 23)
    shoulders = np.repeat(positions, powers.size)
    exponents = np.tile(powers, positions.size)
    model = np.maximum(x[None, :] - shoulders[:, None], 0.0) ** exponents[:, None]
    weights = 1.0 / np.maximum(0.045, np.abs(y))
    scale = np.sqrt(weights)
    weighted_model = model * scale[None, :]
    signal = y * scale
    amplitude = (weighted_model @ signal) / np.maximum(np.sum(weighted_model ** 2, axis=1), 1e-12)
    residual = model * amplitude[:, None] - y[None, :]
    huber = max(0.007, 3.0 * noise, 0.18 * fallback_level / tip_depth)
    loss = np.average(np.where(np.abs(residual) <= huber, residual ** 2,
                               huber * (2.0 * np.abs(residual) - huber)), axis=1, weights=weights)
    # In a rough trace, avoid selecting a flatter onset solely to fit noise.
    best = int(np.argmin(loss + 0.25 * noise ** 2 * (exponents - 2.0) ** 2))
    if shoulders[best] <= positions[0] or shoulders[best] >= positions[-1]:
        return near
    if np.sqrt(loss[best]) > max(0.014, 2.5 * noise, 0.35 * fallback_level / tip_depth):
        return near
    shoulder = float(shoulders[best])
    # A transition requires a visible straight segment before the fitted bend.
    before = (position < shoulder - 0.02) & (position >= shoulder - 0.12)
    if np.count_nonzero(before) < max(8, int(0.06 * arm_length)):
        return near
    if np.percentile(np.abs(change[before] - baseline), 80) > max(0.014, 3.5 * noise):
        return near
    return near + side * arm_length * shoulder


def _estimate_shoulder_along(along: np.ndarray, depth: np.ndarray, tip: int, near_upper: float,
                            near_lower: float, fallback_level: float) -> Tuple[float, float]:
    """Find the transition from the straight rim into each wall of the notch."""
    inside, tip_depth = float(along[tip]), float(depth[tip])
    upper = _estimate_arm_shoulder(along[:tip + 1], depth[:tip + 1], inside,
                                   near_upper, tip_depth, fallback_level, 1)
    lower = _estimate_arm_shoulder(along[tip:], depth[tip:], inside,
                                   near_lower, tip_depth, fallback_level, -1)
    return upper, lower


def _measure_trace(x: np.ndarray, direction: int, options: MeasurementOptions, *,
                   fit_shoulders: bool = False) -> NotchMeasurement:
    y = np.arange(x.size, dtype=np.float64)
    slope, intercept, error = _rim_line(y, x, options.rim_fraction)
    norm = math.hypot(1.0, slope)
    # The tangent follows image y, and the signed normal points into the U.
    along = (y + slope * (x - intercept)) / norm
    depth = direction * (x - intercept - slope * y) / norm
    tip = int(np.argmax(depth))
    tip_depth = float(depth[tip])
    tip_along = float(along[tip])
    shoulder_level = max(0.8, tip_depth * 0.01, 2.5 * error / norm)
    if not 0 < tip < x.size - 1 or shoulder_level >= tip_depth * 0.10:
        raise NotchMeasurementError("Could not establish a stable rim and cavity tip")

    def point(a: float, d: float) -> Point:
        return float(intercept + (slope * a + direction * d) / norm), float((a - slope * direction * d) / norm)

    sections = []
    for percent in options.depth_percentages:
        level = tip_depth * percent / 100.0
        if percent == 100:
            upper_along = lower_along = tip_along
        else:
            cross_level = shoulder_level if percent == 0 else level
            above = np.flatnonzero(depth[:tip] < cross_level)
            below = np.flatnonzero(depth[tip + 1:] < cross_level)
            if not above.size or not below.size:
                raise NotchMeasurementError("A measurement line does not cross both cavity walls")
            upper = int(above[-1])
            lower = int(tip + 1 + below[0])
            upper_along = _crossing(depth, along, upper + 1, upper, cross_level)
            lower_along = _crossing(depth, along, lower - 1, lower, cross_level)
            if percent == 0 and fit_shoulders:
                upper_along, lower_along = _estimate_shoulder_along(
                    along, depth, tip, upper_along, lower_along, shoulder_level)
            if lower_along < upper_along:
                raise NotchMeasurementError("Invalid ordering of the cavity-wall intersections")

        sections.append(NotchSection(percent, level, lower_along - upper_along,
                                     point(upper_along, level), point(lower_along, level)))

    return NotchMeasurement(tip_depth, "right" if direction == 1 else "left",
                            point(tip_along, 0.0), point(tip_along, tip_depth), tuple(sections))


def _crop_image(image: np.ndarray, options: MeasurementOptions) -> Tuple[np.ndarray, int, int]:
    if options.roi is None:
        return image, 0, 0
    x, y, width, height = options.roi
    if not isinstance(image, np.ndarray) or image.ndim < 2:
        raise NotchMeasurementError("Expected a valid image for the configured ROI")
    if x + width > image.shape[1] or y + height > image.shape[0]:
        raise NotchMeasurementError("The configured ROI extends outside the image")
    return image[y:y + height, x:x + width], x, y


def _restore_coordinates(result: NotchMeasurement, offset_x: int, offset_y: int) -> NotchMeasurement:
    if offset_x == 0 and offset_y == 0:
        return result

    def source_xy(point: Point) -> Point:
        return point[0] + offset_x, point[1] + offset_y

    sections = tuple(replace(section, upper_xy=source_xy(section.upper_xy), lower_xy=source_xy(section.lower_xy))
                     for section in result.sections)
    return replace(result, base_at_tip_xy=source_xy(result.base_at_tip_xy), tip_xy=source_xy(result.tip_xy),
                   sections=sections)


def _measure_exterior(gray: np.ndarray, options: MeasurementOptions, binary: bool = False) -> NotchMeasurement:
    bright, dark = _exterior_masks(gray, options, binary)
    trace = _exterior_trace(gray, dark, _side_exterior_masks(bright), options, binary)
    return _measure_trace(trace.x, trace.direction, options, fit_shoulders=True)


def _normalize_binary(mask: np.ndarray, background: str) -> np.ndarray:
    if background not in ("white", "black"):
        raise ValueError("background must be white or black")
    if (not isinstance(mask, np.ndarray) or mask.ndim != 2 or min(mask.shape) < 64
            or mask.dtype.kind not in "bui"):
        raise NotchMeasurementError("Expected a 2-D bool or integer binary mask at least 64 x 64 pixels")
    high = int(mask.max())
    if high not in (1, 255) or np.any((mask != 0) & (mask != high)) or not np.any(mask == 0):
        raise NotchMeasurementError("Binary mask must contain both classes, coded as 0 and 1 or 0 and 255")
    outside = mask != 0 if background == "white" else mask == 0
    return outside.astype(np.uint8) * 255


def measure_notch_binary(mask: np.ndarray, *, background: str = "white",
                         options: MeasurementOptions = DEFAULT_OPTIONS) -> NotchMeasurement:
    """Measure a user-binarized 2-D mask in source pixels, with no grayscale thresholding.

    Supply bool, 0/1 or 0/255 pixels. The connected outside and cavity have the
    high value by default. Use background="black" when they are coded as zero.
    The left or right border of the ROI must expose the outside background.
    """
    cropped, offset_x, offset_y = _crop_image(mask, options)
    result = _measure_exterior(_normalize_binary(cropped, background), options, binary=True)
    return _restore_coordinates(result, offset_x, offset_y)


def _measure_legacy(gray: np.ndarray, edge: str, options: MeasurementOptions) -> NotchMeasurement:
    height, width = gray.shape
    scale = min(1.0, 640.0 / max(height, width))
    reduced = cv2.resize(gray, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
    if min(reduced.shape) < 48:
        raise NotchMeasurementError("Expected a close-up ROI with a near-vertical rim")
    smooth = cv2.GaussianBlur(reduced, (0, 0), 1.35, sigmaY=1.15)
    gradient = cv2.Sobel(smooth, cv2.CV_32F, 1, 0, ksize=3, scale=0.125)
    rows = np.arange(0, reduced.shape[0], 2, dtype=np.int32)
    def measure_trace(trace_gradient: np.ndarray,
                      evidence: Optional[Tuple[np.ndarray, np.ndarray]] = None) -> NotchMeasurement:
        trace = _choose_trace(trace_gradient, rows, edge, options, white_evidence=evidence)
        x = _refine_trace(gray, trace, rows, reduced.shape, bridge_gaps=evidence is not None)
        return _measure_trace(x, trace.direction, options)

    def measure_white_cavity() -> NotchMeasurement:
        evidence = _white_edge_evidence(smooth)
        if evidence is None:
            raise NotchMeasurementError("Could not establish a bright cavity beside a dark outline")
        # Greater vertical smoothing bridges a short gap in the edge from glare.
        softened = cv2.GaussianBlur(reduced, (0, 0), 1.65, sigmaY=3.5)
        softened_gradient = cv2.Sobel(softened, cv2.CV_32F, 1, 0, ksize=3, scale=0.125)
        vertical = cv2.Sobel(softened, cv2.CV_32F, 0, 1, ksize=3, scale=0.125)
        softened_gradient *= np.clip(np.abs(softened_gradient) / (0.9 * np.abs(vertical) + 0.3), 0.35, 1)
        return measure_trace(softened_gradient, evidence)

    if edge == "white_background":
        result = measure_white_cavity()
    else:
        try:
            result = measure_trace(gradient)
        except NotchMeasurementError as regular_error:
            if edge == "strongest":
                raise
            try:
                result = measure_white_cavity()
            except NotchMeasurementError:
                raise regular_error from None
    return result


def measure_notch(image: np.ndarray, *, edge: str = "exterior",
                  options: MeasurementOptions = DEFAULT_OPTIONS) -> NotchMeasurement:
    """Return notch widths in source px at depths perpendicular to the rim.

    The default requires a near-white background connected to the left or right
    edge of the ROI and measures its first dark outline. The complete U and the
    straight rim above and below it must fit inside the ROI. Grayscale, OpenCV
    BGR and BGRA images may be uint8 or uint16 (full-scale white in exterior mode).
    Use an explicit legacy mode for a scene without the near-white background.
    """
    if edge not in EDGE_MODES:
        raise ValueError("edge must be one of {}".format(", ".join(EDGE_MODES)))
    cropped, offset_x, offset_y = _crop_image(image, options)
    gray = _to_gray(cropped, absolute_white=edge == "exterior")
    result = _measure_exterior(gray, options) if edge == "exterior" else _measure_legacy(gray, edge, options)
    return _restore_coordinates(result, offset_x, offset_y)


def _validate_um_per_pixel(scale: float) -> None:
    if type(scale) not in (int, float) or not math.isfinite(scale) or scale <= 0:
        raise ValueError("um_per_pixel must be a positive finite number in um/px")


def _width_label(section: NotchSection, um_per_pixel: Optional[float]) -> str:
    if um_per_pixel is None:
        return "{}%  {:,.1f} px".format(section.percent, section.width_px)
    return "{}%  {:,.2f} um".format(section.percent, section.width_px * um_per_pixel)


def _draw_widths(canvas: np.ndarray, measurement: NotchMeasurement, size: float,
                 um_per_pixel: Optional[float]) -> None:
    height, width = canvas.shape[:2]
    style_scale = min(height / 1200.0, width / 400.0)
    ink = (21, 22, 23)
    cyan = (225, 255, 80)
    font = cv2.FONT_HERSHEY_SIMPLEX
    font_size = 0.80 * style_scale
    font_thickness = max(1, round(2 * style_scale))
    padding = max(2, round(13 * style_scale))
    gap = padding + 1
    labels = []

    def xy(point: Point) -> Tuple[int, int]:
        return tuple(int(round((value + 0.5) * size - 0.5)) for value in point)

    for section in measurement.sections:
        if section.percent == 100:
            continue
        upper, lower = xy(section.upper_xy), xy(section.lower_xy)
        cv2.line(canvas, upper, lower, ink, max(2, round(8 * style_scale)), cv2.LINE_AA)
        cv2.line(canvas, upper, lower, cyan, max(1, round(4 * style_scale)), cv2.LINE_AA)
        for point in (upper, lower):
            cv2.circle(canvas, point, max(2, round(7 * style_scale)), ink, -1, cv2.LINE_AA)
            cv2.circle(canvas, point, max(1, round(4 * style_scale)), cyan, -1, cv2.LINE_AA)
        labels.append((upper, _width_label(section, um_per_pixel)))

    previous_bottom = 0
    for (x, y), label in labels:
        (text_width, text_height), baseline = cv2.getTextSize(label, font, font_size, font_thickness)
        box_width = text_width + padding * 2
        box_height = text_height + baseline + max(4, round(19 * style_scale))
        left = x + gap if measurement.direction == "right" else x - gap - box_width
        left = max(2, min(left, width - box_width - 2))
        top = min(max(2, y - box_height, previous_bottom + max(2, round(4 * style_scale))), height - box_height - 2)
        cv2.rectangle(canvas, (left, top), (left + box_width, top + box_height), ink, -1)
        text_y = top + text_height + max(2, round(8 * style_scale))
        cv2.putText(canvas, label, (left + padding, text_y), font, font_size, cyan, font_thickness, cv2.LINE_AA)
        previous_bottom = top + box_height


def draw_measurement(image: np.ndarray, measurement: NotchMeasurement, max_side: int = 1400,
                     *, widths_only: bool = False, um_per_pixel: Optional[float] = None) -> np.ndarray:
    """Draw measurement lines on a preview, with calibrated um labels when supplied."""
    if um_per_pixel is not None:
        _validate_um_per_pixel(um_per_pixel)
    gray = _to_gray(image)
    if image.dtype == np.uint8 and image.ndim == 3 and image.shape[2] == 3:
        canvas = image.copy()
    else:
        canvas = cv2.cvtColor(gray.astype(np.uint8), cv2.COLOR_GRAY2BGR)
    longest_side = max(canvas.shape[:2])
    requested_side = max(600, longest_side) if widths_only else longest_side
    size = min(max_side, requested_side) / longest_side
    if size != 1.0:
        interpolation = cv2.INTER_AREA if size < 1.0 else cv2.INTER_LINEAR
        canvas = cv2.resize(canvas, None, fx=size, fy=size, interpolation=interpolation)
    if widths_only:
        _draw_widths(canvas, measurement, size, um_per_pixel)
        return canvas

    def xy(p: Point) -> Tuple[int, int]:
        return int(round(p[0] * size)), int(round(p[1] * size))

    thickness = max(1, round(max(canvas.shape[:2]) / 480))
    font_size = max(canvas.shape[:2]) / 1820.0
    cv2.line(canvas, xy(measurement.base_at_tip_xy), xy(measurement.tip_xy), (90, 140, 250), thickness, cv2.LINE_AA)
    for section in measurement.sections:
        upper, lower = xy(section.upper_xy), xy(section.lower_xy)
        color = (55, 223, 255) if section.percent == 0 else (205, 255, 75)
        cv2.line(canvas, upper, lower, color, thickness, cv2.LINE_AA)
        cv2.circle(canvas, upper, thickness * 2, color, -1, cv2.LINE_AA)
        cv2.circle(canvas, lower, thickness * 2, color, -1, cv2.LINE_AA)
        mid_x = (upper[0] + lower[0]) // 2
        center_y = (upper[1] + lower[1]) // 2
        label_y = max(20, center_y - round(canvas.shape[0] * (0.33 - 0.00275 * section.percent)))
        label = _width_label(section, um_per_pixel)
        label_width = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, font_size, thickness)[0][0]
        label_x = max(3, min(mid_x + 7, canvas.shape[1] - label_width - 5))
        cv2.putText(canvas, label, (label_x, label_y), cv2.FONT_HERSHEY_SIMPLEX,
                    font_size, (12, 12, 12), thickness + 3, cv2.LINE_AA)
        cv2.putText(canvas, label, (label_x, label_y), cv2.FONT_HERSHEY_SIMPLEX,
                    font_size, color, thickness, cv2.LINE_AA)

    return canvas


def _images(source: Path, extensions: Tuple[str, ...], recursive: bool,
            excluded_folders: Tuple[Path, ...]) -> Iterator[Tuple[str, Callable[[], bytes]]]:
    if source.is_dir():
        paths = source.rglob("*") if recursive else source.glob("*")
        for path in sorted(paths):
            relative = path.relative_to(source)
            if any(folder in relative.parents for folder in excluded_folders):
                continue
            if path.is_file() and path.suffix.lower() in extensions:
                yield relative.as_posix(), path.read_bytes
    elif source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as archive:
            for info in sorted(archive.infolist(), key=lambda item: item.filename):
                if not info.is_dir() and PurePosixPath(info.filename).suffix.lower() in extensions:
                    yield info.filename, partial(archive.read, info)
    elif source.suffix.lower() in extensions:
        yield source.name, source.read_bytes
    else:
        raise ValueError("Input must be an image, image folder or ZIP containing images")


def _absolute_path(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return Path(os.path.abspath(path))


def _save_overlay(image: np.ndarray, measurement: NotchMeasurement, path: Path, widths_only: bool,
                  max_side: Optional[int], um_per_pixel: Optional[float]) -> None:
    extension = path.suffix.lower()
    if extension == ".png":
        encoding = [cv2.IMWRITE_PNG_COMPRESSION, 4]
    elif extension in (".jpg", ".jpeg"):
        encoding = [cv2.IMWRITE_JPEG_QUALITY, 91]
    else:
        raise ValueError("overlay_path must use .png, .jpg or .jpeg")
    if max_side is None:
        max_side = 1200 if widths_only else 1400
    overlay = draw_measurement(image, measurement, max_side, widths_only=widths_only, um_per_pixel=um_per_pixel)
    ok, buffer = cv2.imencode(extension, overlay, encoding)
    if not ok:
        raise OSError("Could not encode overlay image")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buffer.tobytes())


def _process_image_data(data: bytes, overlay_path: Optional[Path], edge: str, options: MeasurementOptions,
                        widths_only: bool, preview_max_side: Optional[int],
                        um_per_pixel: Optional[float]) -> NotchMeasurement:
    if not data:
        raise NotchMeasurementError("Image is empty")
    try:
        image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    except cv2.error as exc:
        raise NotchMeasurementError("Could not decode image") from exc
    if image is None:
        raise NotchMeasurementError("Could not decode image")
    measurement = measure_notch(image, edge=edge, options=options)
    if overlay_path is not None:
        _save_overlay(image, measurement, overlay_path, widths_only, preview_max_side, um_per_pixel)
    return measurement


def process_image(image_path: PathInput, *, overlay_path: Optional[PathInput] = None, edge: str = "exterior",
                  options: MeasurementOptions = DEFAULT_OPTIONS, widths_only: bool = True,
                  preview_max_side: Optional[int] = None, um_per_pixel: Optional[float] = None) -> NotchMeasurement:
    """Read and measure one image, optionally saving a preview to overlay_path.

    Returns coordinates and widths in original image pixels. The optional
    um_per_pixel value controls the preview labels. Raises
    NotchMeasurementError if decoding or measurement fails and OSError on I/O errors.
    """
    source = Path(image_path).expanduser()
    overlay = Path(overlay_path).expanduser() if overlay_path is not None else None
    if overlay is not None and _absolute_path(overlay) == _absolute_path(source):
        raise ValueError("overlay_path must be different from the input image path")
    _validate_preview_size(preview_max_side)
    if um_per_pixel is not None:
        _validate_um_per_pixel(um_per_pixel)
    return _process_image_data(source.read_bytes(), overlay, edge, options, widths_only, preview_max_side, um_per_pixel)


def _validate_preview_size(max_side: Optional[int]) -> None:
    if max_side is not None and (type(max_side) is not int or not 320 <= max_side <= 8000):
        raise ValueError("preview_max_side must be null or an integer in 320..8000")


@dataclass(frozen=True)
class _BatchConfig:
    input_dir: Optional[Path] = None
    output_dir: Optional[Path] = None
    recursive: bool = True
    extensions: Tuple[str, ...] = DEFAULT_EXTENSIONS
    edge: str = "exterior"
    um_per_pixel: Optional[float] = None
    preview: str = "widths"
    preview_max_side: Optional[int] = None
    measurement: MeasurementOptions = DEFAULT_OPTIONS

    def __post_init__(self) -> None:
        if type(self.recursive) is not bool:
            raise ValueError("recursive must be true or false")
        if self.edge not in EDGE_MODES:
            raise ValueError("edge must be one of {}".format(", ".join(EDGE_MODES)))
        if self.preview not in ("widths", "full", "none"):
            raise ValueError("preview must be widths, full or none")
        _validate_preview_size(self.preview_max_side)
        if self.um_per_pixel is not None:
            _validate_um_per_pixel(self.um_per_pixel)
        extensions = self.extensions
        if (not isinstance(extensions, (tuple, list)) or not extensions
                or any(not isinstance(ext, str) or ext.lower() not in IMAGE_SUFFIXES for ext in extensions)):
            raise ValueError("extensions must contain supported suffixes: {}".format(", ".join(DEFAULT_EXTENSIONS)))
        object.__setattr__(self, "extensions", tuple(ext.lower() for ext in extensions))


def _run_batch(source: Path, csv_path: Path, overlays: Optional[Path], config: _BatchConfig) -> BatchResult:
    if csv_path.suffix.lower() != ".csv" or _absolute_path(csv_path) == _absolute_path(source):
        raise ValueError("CSV output must be a separate .csv file")

    mirror_folders = config.output_dir is not None and source.is_dir()
    excluded_folders = []
    if source.is_dir():
        input_folder = _absolute_path(source)
        for path in (config.output_dir, overlays):
            if path is None:
                continue
            resolved = _absolute_path(path)
            if input_folder == resolved:
                raise ValueError("use a separate folder for results and overlays")
            if input_folder in resolved.parents:
                excluded_folders.append(resolved.relative_to(input_folder))

    levels = config.measurement.depth_percentages
    scale = config.um_per_pixel
    columns = ["image", "status", "error", "depth_direction", "depth_px"]
    columns += ["width_{}_px".format(p) for p in levels]
    if scale is not None:
        columns += ["depth_um"] + ["width_{}_um".format(p) for p in levels]
    if config.output_dir is not None:
        columns.append("overlay")

    csv_path.parent.mkdir(parents=True, exist_ok=True)
    if overlays is not None:
        overlays.mkdir(parents=True, exist_ok=True)

    widths_only = config.preview == "widths"
    extension = ".png" if widths_only else ".jpg"
    entries = []
    with csv_path.open("w", newline="", encoding="utf-8-sig") as output:
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        images = _images(source, config.extensions, config.recursive, tuple(excluded_folders))
        for index, (name, read_image) in enumerate(images, 1):
            overlay_path = None
            if overlays is not None:
                if mirror_folders:
                    relative = Path(name)
                    overlay_path = overlays / relative.parent / (relative.name + extension)
                else:
                    stem = PurePosixPath(name.replace("\\", "/")).stem
                    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", stem)[:120]
                    overlay_path = overlays / "{:03d}_{}_notch{}".format(index, stem, extension)

            row = {"image": name}
            try:
                result = _process_image_data(read_image(), overlay_path, config.edge, config.measurement,
                                             widths_only, config.preview_max_side, scale)
            except (NotchMeasurementError, cv2.error, OSError, zipfile.BadZipFile) as exc:
                entries.append(ImageResult(name, error=str(exc)))
                row.update(status="error", error=str(exc))
            else:
                entries.append(ImageResult(name, measurement=result, overlay_path=overlay_path))
                row.update(status="ok", depth_direction=result.direction, depth_px="{:.3f}".format(result.depth_px))
                for section in result.sections:
                    row["width_{}_px".format(section.percent)] = "{:.3f}".format(section.width_px)
                if scale is not None:
                    row["depth_um"] = "{:.3f}".format(result.depth_px * scale)
                    for section in result.sections:
                        row["width_{}_um".format(section.percent)] = "{:.3f}".format(section.width_px * scale)
                if overlay_path is not None and config.output_dir is not None:
                    try:
                        row["overlay"] = os.path.relpath(overlay_path, csv_path.parent)
                    except ValueError:  # Windows cannot express relative paths between drives.
                        row["overlay"] = os.path.abspath(overlay_path)
            writer.writerow(row)

    return BatchResult(csv_path, overlays, tuple(entries))


def process_folder(input_dir: PathInput, output_dir: PathInput, *, options: MeasurementOptions = DEFAULT_OPTIONS,
                   edge: str = "exterior", recursive: bool = True, extensions: Tuple[str, ...] = DEFAULT_EXTENSIONS,
                   um_per_pixel: Optional[float] = None, preview: str = "widths",
                   preview_max_side: Optional[int] = None, csv_path: Optional[PathInput] = None,
                   overlays_dir: Optional[PathInput] = None) -> BatchResult:
    """Measure all supported images in a folder and return per-image results.

    Writes notch_measurements.csv and, by default, width previews under output_dir.
    Use preview="none" for CSV only or provide csv_path and overlays_dir to save
    to other paths. Files that fail are reported in the result and CSV.
    """
    source = _absolute_path(Path(input_dir).expanduser())
    if not source.is_dir():
        raise NotADirectoryError("input_dir must point to an image folder: {}".format(source))
    destination = _absolute_path(Path(output_dir).expanduser())
    config = _BatchConfig(output_dir=destination, recursive=recursive, extensions=extensions, edge=edge,
                          um_per_pixel=um_per_pixel, preview=preview, preview_max_side=preview_max_side,
                          measurement=options)
    csv_output = destination / "notch_measurements.csv"
    if csv_path is not None:
        csv_output = _absolute_path(Path(csv_path).expanduser())
    overlays = None
    if config.preview != "none":
        overlays = destination / "overlays" if overlays_dir is None else _absolute_path(Path(overlays_dir).expanduser())
    return _run_batch(source, csv_output, overlays, config)


# ===== 복사 범위 끝 =====
# 다른 프로그램에 붙여 넣을 때는 첫 줄부터 위 표시 직전까지 복사하세요.

import argparse
import json
import sys
from dataclasses import fields


def _load_config(path: Path, um_per_pixel: Optional[float]) -> _BatchConfig:
    path = _absolute_path(path)
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(config, dict):
        raise ValueError("Configuration must be a JSON object")
    geometry = {field.name: config.pop(field.name) for field in fields(MeasurementOptions) if field.name in config}
    unknown = config.keys() - {field.name for field in fields(_BatchConfig) if field.name != "measurement"}
    if unknown:
        raise ValueError("Unknown configuration keys: {}".format(", ".join(sorted(unknown))))

    for name in ("input_dir", "output_dir"):
        if name in config:
            value = config[name]
            if not isinstance(value, str) or not value.strip():
                raise ValueError("{} must be a folder path".format(name))
            config[name] = _absolute_path(path.parent / Path(value).expanduser())
    if um_per_pixel is not None:
        config["um_per_pixel"] = um_per_pixel
    return _BatchConfig(measurement=MeasurementOptions(**geometry), **config)


def _report_batch(result: BatchResult) -> int:
    for image in result.images:
        if not image.ok:
            print("{}: {}".format(image.image, image.error), file=sys.stderr)
    if not result.total:
        print("No supported images found", file=sys.stderr)
        return 2
    print("Measured {} / {} images. CSV: {}".format(result.succeeded, result.total, result.csv_path))
    if result.overlays_dir is not None:
        print("Previews: {}".format(result.overlays_dir))
    return 1 if result.failed else 0


def _prompt_um_per_pixel() -> Optional[float]:
    while True:
        try:
            value = input("1 pixel in um (e.g. 0.5, Enter to use px): ").strip()
        except EOFError:
            return None
        if not value:
            return None
        try:
            scale = float(value)
            _validate_um_per_pixel(scale)
        except ValueError:
            print("Enter a positive number in um/px.", file=sys.stderr)
        else:
            return scale


def main(argv: Optional[Tuple[str, ...]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, nargs="?", help="Input folder, single image, or ZIP")
    parser.add_argument("--output-dir", type=Path, help="Separate folder for the CSV and image previews")
    parser.add_argument("--config", type=Path, help="JSON configuration file, e.g. notch_config.json")
    parser.add_argument("--csv", type=Path, help="Override the output CSV path")
    parser.add_argument("--overlays", type=Path, help="Optional folder for marked previews")
    parser.add_argument("--widths-only", action="store_true",
                        help="Save 0/20/40/60/80%% width previews as PNG (default folder: notch_overlays)")
    parser.add_argument("--edge", choices=EDGE_MODES, help="Contour selection mode")
    parser.add_argument("--um-per-pixel", type=float, help="Micrometers per input pixel for CSV and preview labels")
    args = parser.parse_args(argv)
    try:
        config = (_load_config(args.config, args.um_per_pixel) if args.config
                  else _BatchConfig(um_per_pixel=args.um_per_pixel))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    source = args.input or config.input_dir
    output_dir = args.output_dir or config.output_dir
    if source is None:
        parser.error("Set input_dir in the configuration or pass the input path")
    if not source.exists():
        parser.error("input path does not exist")
    if args.input is None and not source.is_dir():
        parser.error("input_dir must point to an image folder")
    if args.config and output_dir is None:
        parser.error("Set output_dir in the configuration or pass --output-dir")

    csv_path = args.csv or (output_dir or Path(".")) / "notch_measurements.csv"
    preview = "widths" if args.widths_only else (config.preview if output_dir else "full")
    overlays = args.overlays
    if preview != "none" and overlays is None:
        if output_dir:
            overlays = output_dir / "overlays"
        elif args.widths_only:
            overlays = Path("notch_overlays")
    if preview == "none":
        overlays = None

    try:
        config = replace(config, output_dir=output_dir, edge=args.edge or config.edge, preview=preview)
        result = _run_batch(source, csv_path, overlays, config)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return _report_batch(result)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(main())

    try:
        # 인수 없이 실행할 때 여기서 경로와 측정값을 바꾸세요.
        INPUT_DIR = Path(__file__).parent / "images"   # 예: r"D:\wafer\images"
        OUTPUT_DIR = Path(__file__).parent / "results"  # 예: r"D:\wafer\results"

        OPTIONS = MeasurementOptions(
            depth_percentages=(0, 20, 40, 60, 80, 100),
            roi=None,  # 전체 이미지 또는 (x, y, 폭, 높이)
            search_x_fraction=(0.05, 0.95),  # 가로 탐색 범위
            rim_fraction=0.10,  # 입구 기준선에 사용할 위아래 행 비율
            min_depth_fraction=0.035,  # 이미지 폭 대비 최소 검출 깊이
            background_white_min=245,  # 흰 배경의 최소 밝기
            outline_dark_max=170,  # 검은 외곽의 최대 밝기
        )
        EDGE = "exterior"  # "exterior", "inner", "white_background", "strongest" 중 선택
        RECURSIVE = True  # 하위 폴더 포함
        EXTENSIONS = DEFAULT_EXTENSIONS  # 예: (".png", ".jpg")
        UM_PER_PIXEL = None  # 예: 0.5. None이면 터미널에서 직접 입력
        PREVIEW = "widths"  # "widths", "full", "none" 중 선택
        PREVIEW_MAX_SIDE = 1200  # 미리보기의 최대 변 길이
        CSV_PATH = None  # None이면 OUTPUT_DIR / "notch_measurements.csv"
        OVERLAYS_DIR = None  # None이면 OUTPUT_DIR / "overlays"

        if UM_PER_PIXEL is None and sys.stdin is not None and sys.stdin.isatty():
            UM_PER_PIXEL = _prompt_um_per_pixel()
        batch = process_folder(
            INPUT_DIR,
            OUTPUT_DIR,
            options=OPTIONS,
            edge=EDGE,
            recursive=RECURSIVE,
            extensions=EXTENSIONS,
            um_per_pixel=UM_PER_PIXEL,
            preview=PREVIEW,
            preview_max_side=PREVIEW_MAX_SIDE,
            csv_path=CSV_PATH,
            overlays_dir=OVERLAYS_DIR,
        )
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
    sys.exit(_report_batch(batch))
