"""Measure the width of a side-facing U notch in a close-up image."""

import argparse
import csv
import json
import math
import os
import re
import sys
import zipfile
from dataclasses import dataclass, fields, replace
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Callable, Iterator, Optional, Tuple

import cv2
import numpy as np


Point = Tuple[float, float]
PERCENTAGES = (0, 20, 40, 60, 80, 100)
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}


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


@dataclass(frozen=True)
class MeasurementOptions:
    depth_percentages: Tuple[int, ...] = PERCENTAGES
    roi: Optional[Tuple[int, int, int, int]] = None
    search_x_fraction: Tuple[float, float] = (0.05, 0.95)
    rim_fraction: float = 0.10
    min_depth_fraction: float = 0.035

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


def _to_gray(image: np.ndarray) -> np.ndarray:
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


def _choose_trace(gradient: np.ndarray, rows: np.ndarray, edge: str, options: MeasurementOptions) -> _Trace:
    height, width = gradient.shape
    left, right = (round(width * limit) for limit in options.search_x_fraction)
    middle = len(rows) // 2
    traces = []
    for polarity in (-1, 1):
        strength = np.maximum(0.0, polarity * gradient[rows, left:right])
        reward = np.minimum(3.0, np.log1p(strength / 1.5))
        forward, upper = _track_to_middle(reward[:middle + 1])
        backward, lower = _track_to_middle(reward[:middle - 1:-1])
        middle_strength = strength[middle]
        peaks = np.flatnonzero(
            (middle_strength[1:-1] >= middle_strength[:-2])
            & (middle_strength[1:-1] > middle_strength[2:])
            & (middle_strength[1:-1] >= 0.65)
        ) + 1
        combined = forward + backward - reward[middle]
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
            if nominal_strength < 0.85 or local_strength.min() < max(0.6, 0.24 * nominal_strength):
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
            if np.percentile(expected[start:end + 1] - intrusion[start:end + 1], 90) > depth * 0.08:
                continue
            broad = cv2.GaussianBlur(intrusion[:, None], (1, 0), 0, sigmaY=max(2.0, len(rows) * 0.012))[:, 0]
            peak_excess = float(np.max(intrusion - broad)) / depth
            score = float(combined[seed] / len(rows))
            strength_consistency = min(1.0, float(local_strength.min()) / (0.65 * nominal_strength))
            score *= (depth / width) ** 0.30 * strength_consistency
            score /= (1.0 + 0.22 * rim_error) * (1.0 + 4.5 * peak_excess)
            traces.append(_Trace(x, polarity, slope * rows[middle] + intercept, direction, depth, tip, score))
    if not traces:
        raise NotchMeasurementError("Could not trace one complete U notch and both rim flanks")

    best = max(traces, key=lambda trace: trace.score)
    if edge == "strongest":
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


def _refine_trace(gray: np.ndarray, trace: _Trace, rows: np.ndarray, reduced_shape: Tuple[int, int]) -> np.ndarray:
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
    return cv2.GaussianBlur(refined[:, None], (1, 0), 0, sigmaY=max(1.0, height * 0.003))[:, 0]


def _crossing(depth: np.ndarray, along: np.ndarray, index: int, adjacent: int, level: float) -> float:
    fraction = (level - depth[adjacent]) / (depth[index] - depth[adjacent])
    return float(along[adjacent] + fraction * (along[index] - along[adjacent]))


def _measure_trace(x: np.ndarray, direction: int, options: MeasurementOptions) -> NotchMeasurement:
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
            if lower_along < upper_along:
                raise NotchMeasurementError("Invalid ordering of the cavity-wall intersections")

        sections.append(NotchSection(percent, level, lower_along - upper_along,
                                     point(upper_along, level), point(lower_along, level)))

    return NotchMeasurement(tip_depth, "right" if direction == 1 else "left",
                            point(tip_along, 0.0), point(tip_along, tip_depth), tuple(sections))


def measure_notch(image: np.ndarray, *, edge: str = "inner",
                  options: MeasurementOptions = DEFAULT_OPTIONS) -> NotchMeasurement:
    """Return widths at the configured depths in source px for a near-vertical rim ROI.

    Use an ROI containing one U notch, both complete shoulders and some straight
    rim beyond them. Input is grayscale, OpenCV BGR/BGRA, uint8 or uint16.
    Coordinates are image (x, y), and depth is perpendicular to the fitted rim.
    Set edge="strongest" to use the best-supported contour without preferring
    the opening-facing edge of a paired band.
    """
    if edge not in ("inner", "strongest"):
        raise ValueError("edge must be 'inner' or 'strongest'")
    offset_x = offset_y = 0
    if options.roi is not None:
        offset_x, offset_y, roi_width, roi_height = options.roi
        if not isinstance(image, np.ndarray) or image.ndim < 2:
            raise NotchMeasurementError("Expected a valid image for the configured ROI")
        end_x, end_y = offset_x + roi_width, offset_y + roi_height
        if end_x > image.shape[1] or end_y > image.shape[0]:
            raise NotchMeasurementError("The configured ROI extends outside the image")
        image = image[offset_y:end_y, offset_x:end_x]
    gray = _to_gray(image)
    height, width = gray.shape
    scale = min(1.0, 640.0 / max(height, width))
    reduced = cv2.resize(gray, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
    if min(reduced.shape) < 48:
        raise NotchMeasurementError("Expected a close-up ROI with a near-vertical rim")
    smooth = cv2.GaussianBlur(reduced, (0, 0), 1.35, sigmaY=1.15)
    gradient = cv2.Sobel(smooth, cv2.CV_32F, 1, 0, ksize=3, scale=0.125)
    rows = np.arange(0, reduced.shape[0], 2, dtype=np.int32)
    trace = _choose_trace(gradient, rows, edge, options)
    x = _refine_trace(gray, trace, rows, reduced.shape)
    result = _measure_trace(x, trace.direction, options)
    if offset_x == 0 and offset_y == 0:
        return result

    def source_xy(point: Point) -> Point:
        return point[0] + offset_x, point[1] + offset_y

    sections = tuple(replace(section, upper_xy=source_xy(section.upper_xy), lower_xy=source_xy(section.lower_xy))
                     for section in result.sections)
    return replace(result, base_at_tip_xy=source_xy(result.base_at_tip_xy), tip_xy=source_xy(result.tip_xy),
                   sections=sections)


def _draw_widths(canvas: np.ndarray, measurement: NotchMeasurement, size: float) -> None:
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
        if not 0 < section.percent < 100:
            continue
        upper, lower = xy(section.upper_xy), xy(section.lower_xy)
        cv2.line(canvas, upper, lower, ink, max(2, round(8 * style_scale)), cv2.LINE_AA)
        cv2.line(canvas, upper, lower, cyan, max(1, round(4 * style_scale)), cv2.LINE_AA)
        for point in (upper, lower):
            cv2.circle(canvas, point, max(2, round(7 * style_scale)), ink, -1, cv2.LINE_AA)
            cv2.circle(canvas, point, max(1, round(4 * style_scale)), cyan, -1, cv2.LINE_AA)
        labels.append((upper, "{}%  {:,.1f} px".format(section.percent, section.width_px)))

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
                     *, widths_only: bool = False) -> np.ndarray:
    """Draw measurement lines on an 8-bit color preview."""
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
        _draw_widths(canvas, measurement, size)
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
        label = "{}%  {:.1f} px".format(section.percent, section.width_px)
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


@dataclass(frozen=True)
class _BatchConfig:
    input_dir: Optional[Path] = None
    output_dir: Optional[Path] = None
    recursive: bool = True
    extensions: Tuple[str, ...] = tuple(sorted(IMAGE_SUFFIXES))
    edge: str = "inner"
    um_per_pixel: Optional[float] = None
    preview: str = "widths"
    preview_max_side: Optional[int] = None
    measurement: MeasurementOptions = DEFAULT_OPTIONS


def _load_config(path: Path) -> _BatchConfig:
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
    if "extensions" in config:
        extensions = config["extensions"]
        if (not isinstance(extensions, list) or not extensions
                or any(not isinstance(ext, str) or ext.lower() not in IMAGE_SUFFIXES for ext in extensions)):
            raise ValueError("extensions must contain supported suffixes: {}".format(", ".join(sorted(IMAGE_SUFFIXES))))
        config["extensions"] = tuple(ext.lower() for ext in extensions)
    batch = _BatchConfig(measurement=MeasurementOptions(**geometry), **config)
    if type(batch.recursive) is not bool:
        raise ValueError("recursive must be true or false")
    if batch.edge not in ("inner", "strongest"):
        raise ValueError("edge must be inner or strongest")
    if batch.preview not in ("widths", "full", "none"):
        raise ValueError("preview must be widths, full or none")
    if batch.preview_max_side is not None and (
            type(batch.preview_max_side) is not int or not 320 <= batch.preview_max_side <= 8000):
        raise ValueError("preview_max_side must be null or an integer in 320..8000")
    return batch


def main(argv: Optional[Tuple[str, ...]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, nargs="?", help="Input folder, single image, or ZIP")
    parser.add_argument("--output-dir", type=Path, help="Separate folder for the CSV and image previews")
    parser.add_argument("--config", type=Path, help="JSON configuration file, e.g. notch_config.json")
    parser.add_argument("--csv", type=Path, help="Override the output CSV path")
    parser.add_argument("--overlays", type=Path, help="Optional folder for marked previews")
    parser.add_argument("--widths-only", action="store_true",
                        help="Save 20/40/60/80%% width previews as PNG (default folder: notch_overlays)")
    parser.add_argument("--edge", choices=("inner", "strongest"), help="Contour choice for reflective bands")
    parser.add_argument("--um-per-pixel", type=float, help="Optional calibrated, isotropic micrometers per input pixel")
    args = parser.parse_args(argv)
    try:
        config = _load_config(args.config) if args.config else _BatchConfig()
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

    scale = args.um_per_pixel if args.um_per_pixel is not None else config.um_per_pixel
    if scale is not None and (type(scale) not in (int, float) or not math.isfinite(scale) or scale <= 0):
        parser.error("um_per_pixel must be null or a positive finite number")
    edge = args.edge or config.edge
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

    if csv_path.suffix.lower() != ".csv" or _absolute_path(csv_path) == _absolute_path(source):
        parser.error("--csv must be a separate .csv file")
    mirror_folders = output_dir is not None and source.is_dir()
    excluded_folders = []
    if source.is_dir():
        input_folder = _absolute_path(source)
        for path in (output_dir, overlays):
            if path is None:
                continue
            resolved = _absolute_path(path)
            if input_folder == resolved:
                parser.error("use a separate folder for results and overlays")
            if input_folder in resolved.parents:
                excluded_folders.append(resolved.relative_to(input_folder))

    levels = config.measurement.depth_percentages
    columns = ["image", "status", "error", "depth_direction", "depth_px"]
    columns += ["width_{}_px".format(p) for p in levels]
    if scale is not None:
        columns += ["depth_um"] + ["width_{}_um".format(p) for p in levels]
    if output_dir:
        columns.append("overlay")

    total = succeeded = 0
    try:
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        if overlays:
            overlays.mkdir(parents=True, exist_ok=True)
        with csv_path.open("w", newline="", encoding="utf-8-sig") as output:
            writer = csv.DictWriter(output, fieldnames=columns)
            writer.writeheader()
            for name, read_image in _images(source, config.extensions, config.recursive, tuple(excluded_folders)):
                total += 1
                row = {"image": name}
                try:
                    data = read_image()
                    if not data:
                        raise NotchMeasurementError("Image is empty")
                    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
                    result = measure_notch(image, edge=edge, options=config.measurement)
                    if overlays:
                        if preview == "widths":
                            overlay = draw_measurement(image, result, config.preview_max_side or 1200, widths_only=True)
                            extension = ".png"
                            encode_options = [cv2.IMWRITE_PNG_COMPRESSION, 4]
                        else:
                            overlay = draw_measurement(image, result, config.preview_max_side or 1400)
                            extension = ".jpg"
                            encode_options = [cv2.IMWRITE_JPEG_QUALITY, 91]
                        ok, encoded = cv2.imencode(extension, overlay, encode_options)
                        if not ok:
                            raise OSError("Could not encode overlay image")
                        if mirror_folders:
                            relative = Path(name)
                            overlay_path = overlays / relative.parent / (relative.name + extension)
                        else:
                            stem = PurePosixPath(name.replace("\\", "/")).stem
                            stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", stem)[:120]
                            overlay_path = overlays / "{:03d}_{}_notch{}".format(total, stem, extension)
                        overlay_path.parent.mkdir(parents=True, exist_ok=True)
                        overlay_path.write_bytes(encoded.tobytes())
                        if output_dir:
                            try:
                                row["overlay"] = os.path.relpath(overlay_path, csv_path.parent)
                            except ValueError:  # Windows cannot express relative paths between drives.
                                row["overlay"] = os.path.abspath(overlay_path)
                    row.update(status="ok", depth_direction=result.direction, depth_px="{:.3f}".format(result.depth_px))
                    for section in result.sections:
                        row["width_{}_px".format(section.percent)] = "{:.3f}".format(section.width_px)
                    if scale is not None:
                        row["depth_um"] = "{:.3f}".format(result.depth_px * scale)
                        for section in result.sections:
                            row["width_{}_um".format(section.percent)] = "{:.3f}".format(section.width_px * scale)
                    succeeded += 1
                except (NotchMeasurementError, cv2.error, OSError, zipfile.BadZipFile) as exc:
                    row.update(status="error", error=str(exc))
                    print("{}: {}".format(name, exc), file=sys.stderr)
                writer.writerow(row)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not total:
        print("No supported images found", file=sys.stderr)
        return 2
    print("Measured {} / {} images. CSV: {}".format(succeeded, total, csv_path))
    if overlays:
        print("Previews: {}".format(overlays))
    return 0 if total == succeeded else 1


if __name__ == "__main__":
    sys.exit(main())
