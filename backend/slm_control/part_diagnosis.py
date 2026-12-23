"""Part-level visual features for the registered eight-square SLM specimen.

The two calibrated visible-light images share the same 800 x 600 print
coordinate system; parts 5--8 are the unchanged reference row.
"""
from __future__ import annotations

import cv2
import numpy as np
import hashlib
import json
from functools import lru_cache
from pathlib import Path
from time import perf_counter

TARGET_PART_ID = 0
REFERENCE_PART_IDS = (4, 5, 6, 7)
NORMAL_POWER = 120
CONFIDENCE = .8
MODEL_DIR = Path(__file__).resolve().parents[1] / "inference_models" / "slm-part-power"

# Coordinates measured from the 2026-12-23 calibrated trial images.
# Index 0 is physical block 1, then left-to-right in the two rows.
X_RANGES = ((44, 180), (207, 347), (423, 570), (590, 738))
Y_RANGES = ((47, 204), (395, 555))
PART_BOXES = [(x0, y0, x1, y1) for y0, y1 in Y_RANGES for x0, x1 in X_RANGES]


def crop_part(image, part_index):
    if image.shape[:2] != (600, 800):
        raise ValueError("零件模型要求 800×600 矫正图像")
    if not 0 <= part_index < len(PART_BOXES):
        raise ValueError("零件编号超出登记范围")
    x0, y0, x1, y1 = PART_BOXES[part_index]
    return image[y0:y1, x0:x1]


def patch_features(patch):
    # Interior texture avoids small calibration shifts at the boundary.
    h, w = patch.shape[:2]
    inner = patch[max(1, h//10):h-h//10, max(1, w//10):w-w//10]
    gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY).astype(np.float32)
    blurred = cv2.GaussianBlur(gray, (0, 0), 1.2)
    high = np.abs(gray - blurred)
    lap = np.abs(cv2.Laplacian(gray, cv2.CV_32F))
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.magnitude(gx, gy)
    values = [
        gray.mean(), gray.std(), *np.percentile(gray, [5, 10, 25, 50, 75, 90, 95]),
        high.mean(), high.std(), *np.percentile(high, [50, 75, 90, 95, 99]),
        lap.mean(), lap.std(), *np.percentile(lap, [50, 75, 90, 95, 99]),
        grad.mean(), grad.std(), *np.percentile(grad, [50, 75, 90, 95]),
        np.abs(gx).mean(), np.abs(gy).mean(),
    ]
    for channel in cv2.split(inner):
        values.extend([channel.mean(), channel.std(), *np.percentile(channel, [10, 50, 90])])
    # Two spatial frequency bands and horizontal/vertical anisotropy.
    normalized = (gray - gray.mean()) / max(gray.std(), 1)
    spectrum = np.abs(np.fft.fftshift(np.fft.fft2(normalized)))**2
    yy, xx = np.ogrid[:gray.shape[0], :gray.shape[1]]
    radial = np.sqrt(((yy-gray.shape[0]/2)/gray.shape[0])**2 +
                     ((xx-gray.shape[1]/2)/gray.shape[1])**2)
    total = max(float(spectrum.sum()), 1)
    values.extend([float(spectrum[(radial >= lo) & (radial < hi)].sum()/total)
                   for lo, hi in ((0.02, .08), (.08, .16), (.16, .25), (.25, .5))])
    gray_norm = cv2.equalizeHist(gray.astype(np.uint8))
    lap_norm = np.abs(cv2.Laplacian(gray_norm, cv2.CV_32F))
    values.extend([lap_norm.mean(), lap_norm.std(), *np.percentile(lap_norm, [50,90,95])])
    return np.asarray(values, dtype=np.float32)


def all_part_features(images):
    return np.asarray([[patch_features(crop_part(image, index))
                        for index in range(8)] for image in images], dtype=np.float32)


def part_vector(features, target, mode="relative"):
    if not 0 <= target < 4:
        raise ValueError("该试验模型只训练上排四个目标零件")
    parts = features[:, target, :]
    peer = features[:, target + 4, :]
    control = np.median(features[:, 4:, :], axis=1)
    peer_rel = (parts-peer)/(np.abs(peer)+1)
    control_rel = (parts-control)/(np.abs(control)+1)
    if mode == "relative":
        return np.concatenate([peer_rel.flatten(), control_rel.flatten()])
    if mode == "full":
        return np.concatenate([parts.flatten(), peer_rel.flatten(), control_rel.flatten()])
    if mode == "absolute":
        return parts.flatten()
    raise ValueError("未知特征模式")


def extract_part_vector(images, target, mode="relative"):
    if len(images) != 2:
        raise ValueError("需要两个矫正后的可见光视角")
    return part_vector(all_part_features(images), target, mode)


@lru_cache(maxsize=1)
def load_part_model():
    import joblib
    metadata = json.loads((MODEL_DIR / "model_metadata.json").read_text(encoding="utf-8"))
    path = MODEL_DIR / "model.joblib"
    if hashlib.sha256(path.read_bytes()).hexdigest() != metadata.get("sha256"):
        raise RuntimeError("单零件识别模型校验失败")
    model = joblib.load(path)
    if set(model.classes_) != {"normal", "HEW", "LEL"} or metadata["part_boxes"] != [list(box) for box in PART_BOXES]:
        raise RuntimeError("单零件模型类别或区域不匹配")
    return model, metadata["feature_mode"]


def classify_part(images):
    start = perf_counter()
    model, mode = load_part_model()
    for image in images:
        for index in (TARGET_PART_ID, *REFERENCE_PART_IDS):
            if crop_part(image, index).std() < 2:
                raise ValueError("目标或参照区域图像近乎空白")
    vector = extract_part_vector(images, TARGET_PART_ID, mode)[None, :]
    label = str(model.predict(vector)[0])
    scores = dict(zip(model.classes_, model.predict_proba(vector)[0].tolist()))
    confidence = scores[label]
    return {"label": label if confidence >= CONFIDENCE else "review",
            "predicted_label": label, "confidence": confidence, "scores": scores,
            "elapsed_ms": (perf_counter() - start) * 1000}
