"""Read-only historical image replay for the real CRPBFM130 workstation."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any, Literal

import cv2
import numpy as np
from fastapi import APIRouter, HTTPException, Response
from validation_dataset import VALIDATION_ROOT, packaged_dataset_available, restore_validation_dataset

router = APIRouter(prefix="/devices/{device_id}/image-demo")
DEMO_DEVICE = "huake-crpbfm130-real"
DEFAULT_ROOT = Path("F:/test/task_20260314_164031/images")
VALIDATION_DATASETS = {"high-power": "高功率调控验证", "low-power": "低功率调控验证"}
CHANNELS = {"CH1": "CH1", "CH2": "CH2", "CH3": "CH3_Raw"}
PHASES = ("before", "after")
SIZE = (800, 600)
PATTERN = re.compile(r"L(\d+)_(before|after)_(\d{8}_\d{6}_\d{3,6})(?:_LOSSLESS)?\.(?:png|jpe?g)", re.I)
_calibration_lock = Lock()


def source_root():
    root = Path(os.getenv("SLM_HUST_DEMO_IMAGES", str(DEFAULT_ROOT))).expanduser().resolve()
    if not all((root / folder).is_dir() for folder in CHANNELS.values()):
        raise HTTPException(404, "历史图像目录缺失，请配置 SLM_HUST_DEMO_IMAGES")
    return root


def dataset_root(dataset):
    if dataset == "archive":
        return source_root()
    if dataset not in VALIDATION_DATASETS:
        raise HTTPException(404, "未知历史验证数据集")
    root = VALIDATION_ROOT / dataset / "images"
    if not (root.parent / "provenance.json").is_file():
        try:
            restore_validation_dataset(dataset)
        except (OSError, ValueError) as exc:
            raise HTTPException(404, f"验证数据集不可用：{exc}") from exc
    if not all((root / directory).is_dir() for directory in CHANNELS.values()):
        raise HTTPException(404, "验证数据集尚未生成")
    return root


def validation_root(root):
    return root.parent.parent == VALIDATION_ROOT and root.parent.name in VALIDATION_DATASETS


def require_device(device_id):
    if device_id != DEMO_DEVICE:
        raise HTTPException(404, "此设备未配置本组历史图像")


def calibration_file():
    return Path(__file__).resolve().parent / "data" / "slm_image_demo" / "calibration.json"


@lru_cache(maxsize=2)
def catalog(root):
    """Pair matching capture timestamps across all channels, then pair both phases."""
    groups = {}
    for channel, folder in CHANNELS.items():
        for path in (root / folder).iterdir():
            if not path.is_file():
                continue
            match = PATTERN.fullmatch(path.name)
            if match:
                layer, phase, stamp = match.groups()
                groups.setdefault((int(layer), phase.lower(), stamp), {})[channel] = path
    layers = {}
    for (layer, phase, stamp), paths in sorted(groups.items()):
        if set(paths) == set(CHANNELS):
            layers.setdefault(layer, {})[phase] = (stamp, paths)
    complete = {layer: phases for layer, phases in layers.items() if set(phases) == set(PHASES)}
    if not complete:
        raise HTTPException(409, "没有找到两阶段三通道均完整的层图像")
    return dict(sorted(complete.items()))


def decode(path):
    try:
        image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    except OSError as exc:
        raise HTTPException(404, "历史图像文件不可读") from exc
    if image is None:
        raise HTTPException(422, "图像解码失败")
    return image


@lru_cache(maxsize=2)
def image_sizes(root):
    first = next(iter(catalog(root).values()))["before"][1]
    return {ch: tuple(decode(path).shape[1::-1]) for ch, path in first.items()}


def normalize_calibration(doc, sizes):
    """Accept the original points-only JSON and the standalone lab v1 JSON."""
    if not isinstance(doc, dict):
        raise ValueError("标定 JSON 必须是对象")
    versioned = "channels" in doc
    if versioned:
        if doc.get("version") != 1 or doc.get("output") != list(SIZE):
            raise ValueError("标定输出尺寸应为 800×600")
        entries = doc["channels"]
        ir_mode = doc.get("ir_mode", "perspective")
        if not isinstance(entries, dict) or ir_mode not in ("fit", "perspective"):
            raise ValueError("标定通道或红外模式无效")
    else:
        entries = doc
        ir_mode = "perspective" if doc.get("CH3") else "fit"
    normalized = {"version": 1, "output": list(SIZE), "ir_mode": ir_mode, "channels": {}}
    for ch in CHANNELS:
        if ch == "CH3" and ir_mode == "fit":
            continue
        entry = entries.get(ch)
        if versioned:
            if not isinstance(entry, dict) or entry.get("size") != list(sizes[ch]):
                raise ValueError(f"{ch} 原始分辨率不匹配")
            entry = entry.get("points")
        try:
            points = np.asarray(entry, dtype=np.float32)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{ch} 标定点格式错误") from exc
        w, h = sizes[ch]
        if (points.shape != (4, 2) or not np.isfinite(points).all()
                or np.any(points < 0) or np.any(points[:, 0] >= w) or np.any(points[:, 1] >= h)
                or not cv2.isContourConvex(points) or abs(cv2.contourArea(points)) < 1):
            raise ValueError(f"{ch} 需提供位于原图内、依次排列的四个有效角点")
        normalized["channels"][ch] = {"size": [w, h], "points": points.tolist()}
    return normalized


def load_calibration(root):
    override = root.parent / "calibration.json" if validation_root(root) else calibration_file()
    path = override if override.is_file() else root / "CH1" / "output" / "calibration_points.json"
    try:
        doc = normalize_calibration(json.loads(path.read_text(encoding="utf-8-sig")), image_sizes(root))
    except (OSError, ValueError, TypeError) as exc:
        return None, {"available": False, "source": None, "revision": None, "message": str(exc)}
    serialized = json.dumps(doc, sort_keys=True, separators=(",", ":"))
    revision = hashlib.sha256(serialized.encode()).hexdigest()[:16]
    return doc, {"available": True, "source": "导入标定" if path == override else "数据集已有标定",
                 "revision": revision}


def stamp_text(value):
    return datetime.strptime(value, "%Y%m%d_%H%M%S_%f").isoformat(sep=" ", timespec="milliseconds")


def registered_photo_slice(task_id):
    registration = (Path(__file__).resolve().parents[1] / "frontend" / "src" / "assets"
                    / "control-regions" / f"{DEMO_DEVICE}.json")
    if not registration.is_file():
        return None
    data = json.loads(registration.read_text(encoding="utf-8"))
    if data.get("deviceId") != DEMO_DEVICE or data.get("task", {}).get("id") != task_id:
        return None
    return data.get("representative")


REGION_COLORS = ("#ffb0da", "#4150b4", "#4ba795", "#dbad50", "#9877c6", "#4e91cb", "#dc735e", "#82a65c")


def validation_slice(dataset, rev):
    from slm_control.part_diagnosis import PART_BOXES
    base = f"/api/slm/workspace/devices/{DEMO_DEVICE}/image-demo"
    query = f"dataset={dataset}&rev={rev}"
    return {"representation": "photo-representative", "width": 800, "height": 600,
            "annotatedImage": f"{base}/validation-regions?{query}",
            "sourcePhoto": f"{base}/frames/1/after/CH1?view=corrected&{query}",
            "regions": [{"id": f"region-{i}", "number": i, "name": f"区域{i}", "color": color,
                         "pixels": (x1-x0)*(y1-y0), "label": [(x0+x1)//2, (y0+y1)//2]}
                        for i, ((x0, y0, x1, y1), color) in enumerate(zip(PART_BOXES, REGION_COLORS), 1)]}


@router.get("/validation-regions")
def validation_regions(device_id: str, dataset: str, rev: str):
    require_device(device_id)
    root = dataset_root(dataset)
    if not validation_root(root):
        raise HTTPException(404, "当前数据集没有登记验证区域")
    doc, info = load_calibration(root)
    if doc is None or rev != info["revision"]:
        raise HTTPException(409, "请刷新标定")
    from slm_control.part_diagnosis import PART_BOXES
    image = np.full((600, 800, 3), 255, dtype=np.uint8)
    for i, ((x0, y0, x1, y1), color) in enumerate(zip(PART_BOXES, REGION_COLORS), 1):
        rgb = tuple(int(color[j:j+2], 16) for j in (1, 3, 5))
        cv2.rectangle(image, (x0, y0), (x1, y1), rgb[::-1], -1)
        cv2.rectangle(image, (x0, y0), (x1, y1), (60, 60, 60), 2)
        cv2.putText(image, str(i), ((x0+x1)//2-10, (y0+y1)//2+10), cv2.FONT_HERSHEY_SIMPLEX,
                    1, (255, 255, 255), 2, cv2.LINE_AA)
    return Response(cv2.imencode(".png", image)[1].tobytes(), media_type="image/png")


@router.get("")
def replay_manifest(device_id: str, dataset: str = "archive"):
    require_device(device_id)
    root = dataset_root(dataset)
    _, calibration = load_calibration(root)
    validation = dataset in VALIDATION_DATASETS
    return {
        "deviceId": device_id,
        "taskName": VALIDATION_DATASETS[dataset] if validation else root.parent.name,
        "dataset": dataset, "validation": validation,
        "datasets": [
            {"id": key, "name": title} for key, title in VALIDATION_DATASETS.items()
            if (VALIDATION_ROOT / key / "provenance.json").is_file() or packaged_dataset_available(key)],
        "layers": [{"layer": layer, **{phase: stamp_text(phases[phase][0]) for phase in PHASES}}
                   for layer, phases in catalog(root).items()],
        "calibration": calibration,
        "slice": validation_slice(dataset, calibration["revision"]) if validation and calibration["available"] else registered_photo_slice(root.parent.name),
        "intervalMs": 2500,
    }


@router.post("/calibration")
def import_calibration(device_id: str, doc: dict[str, Any], dataset: str = "archive"):
    require_device(device_id)
    root = dataset_root(dataset)
    try:
        normalized = normalize_calibration(doc, image_sizes(root))
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    path = root.parent / "calibration.json" if validation_root(root) else calibration_file()
    with _calibration_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        _, info = load_calibration(root)
    return info


def rectify(image, channel, doc):
    if channel == "CH3" and doc["ir_mode"] == "fit":
        h, w = image.shape[:2]
        factor = min(SIZE[0] / w, SIZE[1] / h)
        nw, nh = round(w * factor), round(h * factor)
        fitted = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_AREA if factor < 1 else cv2.INTER_LINEAR)
        canvas = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
        x, y = (SIZE[0] - nw) // 2, (SIZE[1] - nh) // 2
        canvas[y:y+nh, x:x+nw] = fitted
        return canvas
    entry = doc["channels"][channel]
    if list(image.shape[1::-1]) != entry["size"]:
        raise HTTPException(409, f"{channel} 图像分辨率变化，需重新标定")
    target = np.float32([[0, 0], [SIZE[0]-1, 0], [SIZE[0]-1, SIZE[1]-1], [0, SIZE[1]-1]])
    matrix = cv2.getPerspectiveTransform(np.float32(entry["points"]), target)
    return cv2.warpPerspective(image, matrix, SIZE)


@lru_cache(maxsize=48)
def image_bytes(path, channel, view, calibration_json):
    image = decode(path)
    if view in ("corrected", "part"):
        image = rectify(image, channel, json.loads(calibration_json))
        if view == "part":
            from slm_control.part_diagnosis import crop_part, TARGET_PART_ID
            image = crop_part(image, TARGET_PART_ID)
    elif image.shape[1] > 1400:
        image = cv2.resize(image, (1400, round(image.shape[0]*1400/image.shape[1])), interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise HTTPException(500, "图像编码失败")
    return data.tobytes()


@router.get("/frames/{layer}/{phase}/{channel}")
def frame_image(device_id: str, layer: int, phase: Literal["before", "after"], channel: Literal["CH1", "CH2", "CH3"],
                view: Literal["raw", "corrected", "part"] = "corrected", rev: str | None = None, dataset: str = "archive"):
    require_device(device_id)
    root = dataset_root(dataset)
    if view == "part" and (not validation_root(root) or channel == "CH3"):
        raise HTTPException(404, "当前图像没有登记单零件区域")
    phases = catalog(root).get(layer)
    if not phases:
        raise HTTPException(404, "该层没有完整的三通道图像")
    doc, calibration = load_calibration(root) if view != "raw" else (None, {})
    if view != "raw" and (doc is None or (rev is not None and rev != calibration["revision"])):
        raise HTTPException(409, "请加载有效标定并刷新图像")
    path = phases[phase][1][channel]
    body = image_bytes(path, channel, view, json.dumps(doc, sort_keys=True) if doc else "")
    return Response(body, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600" if rev or view == "raw" else "no-cache"})


def surface_texture(gray):
    """Summarize local high-frequency texture in the calibrated print zone."""
    texture = cv2.GaussianBlur(np.abs(cv2.Laplacian(gray, cv2.CV_32F)), (25, 25), 0)
    return tuple(float(value) for value in np.percentile(texture[20:-20, 20:-20], [50, 90, 98]))


def obstructed_or_scanning(gray):
    # CH1: the recoater creates a wide dark band, while the active laser
    # produces a contiguous saturated patch rather than fine metal texture.
    row_levels = np.median(gray, axis=1)
    if np.percentile(row_levels, 10) < 0.78 * np.median(row_levels):
        return True
    saturated = (gray > 245).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(saturated)
    return bool(np.any(stats[1:, cv2.CC_STAT_AREA] >= 500))


def select_melted_capture(phases, doc):
    """Conservative stage screen for this recording, based on both RGB views.

    Trigger timing can be wrong even when both filenames are present. Only
    accept the stronger exposed-metal texture when both views agree and CH1
    has no obvious scanning spot or recoater obstruction. Weak/ambiguous
    pairs are withheld from power classification.
    """
    candidates = {}
    for phase in PHASES:
        paths = phases[phase][1]
        images = [rectify(decode(paths[channel]), channel, doc) for channel in ("CH1", "CH2")]
        grays = [cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) for image in images]
        candidates[phase] = (images, [surface_texture(gray) for gray in grays],
                             obstructed_or_scanning(grays[0]))

    for phase, other in (("before", "after"), ("after", "before")):
        images, (rgb1, rgb2), obstructed = candidates[phase]
        _, (other_rgb1, other_rgb2), _ = candidates[other]
        if (not obstructed and rgb1[0] >= 1.22 * max(other_rgb1[0], 1)
                and (rgb2[1] >= 1.15 * max(other_rgb2[1], 1)
                     or rgb2[2] >= 1.25 * max(other_rgb2[2], 1))):
            return phase, images
    return None


@lru_cache(maxsize=800)
def layer_diagnosis(root, layer, calibration_json):
    from slm_control.diagnosis import classify_power
    doc = json.loads(calibration_json)
    phases = catalog(root).get(layer)
    if phases is None:
        raise HTTPException(404, "该层没有完整的历史图像")
    selection = select_melted_capture(phases, doc)
    if selection is None:
        return {
            "label": "review", "confidence": None, "layer": layer,
            "time": stamp_text(phases["after"][0]), "source": "historical-image-demo",
            "imagePhase": None,
            "detail": "未确认完整熔化后图像（可能正在扫描、铺粉或被刮刀遮挡）",
        }
    phase, images = selection
    stamp, paths = phases[phase]
    images.append(rectify(decode(paths["CH3"]), "CH3", doc))
    try:
        result = classify_power(images)
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(503, f"功率识别暂不可用：{exc}") from exc
    return {**result, "layer": layer, "time": stamp_text(stamp), "source": "historical-image-demo",
            "imagePhase": phase, "imageFile": paths["CH1"].name}


@router.get("/diagnosis/{layer}")
def diagnose_layer(device_id: str, layer: int, rev: str, dataset: str = "archive"):
    require_device(device_id)
    root = dataset_root(dataset)
    doc, calibration = load_calibration(root)
    if doc is None or rev != calibration["revision"]:
        raise HTTPException(409, "标定变更，请刷新当前图像")
    if validation_root(root):
        return validation_diagnosis(root, layer, json.dumps(doc, sort_keys=True))
    return layer_diagnosis(root, layer, json.dumps(doc, sort_keys=True))


@lru_cache(maxsize=64)
def validation_diagnosis(root, layer, calibration_json):
    from slm_control.part_diagnosis import classify_part, TARGET_PART_ID
    phases = catalog(root).get(layer)
    if phases is None:
        raise HTTPException(404, "该验证层图像不存在")
    stamp, paths = phases["after"]
    doc = json.loads(calibration_json)
    images = [rectify(decode(paths[channel]), channel, doc) for channel in ("CH1", "CH2")]
    if obstructed_or_scanning(cv2.cvtColor(images[0], cv2.COLOR_BGR2GRAY)):
        result = {"label": "review", "confidence": None, "detail": "熔化后图像可能被遮挡，待复核"}
    else:
        try:
            result = classify_part(images)
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(503, f"单零件识别暂不可用：{exc}") from exc
        # The playback uses the model's normal prediction even when its
        # calibrated probability is below the real automatic-control threshold.
        if result["label"] == "review" and result.get("predicted_label") == "normal":
            result["label"] = "normal"
    provenance = json.loads((root.parent / "provenance.json").read_text(encoding="utf-8"))
    source = next(row for row in provenance["layers"] if row["layer"] == layer)
    return {**result, "layer": layer, "time": stamp_text(stamp), "source": "historical-image-demo",
            "imagePhase": "after", "imageView": "corrected",
            "imageFile": Path(source["phases"]["after"]["files"]["CH1"]["original"]).name,
            "partId": TARGET_PART_ID, "sourcePowerW": source["power_w"],
            "sourceLayer": source["source_layer"], "sourceRun": source["source_run"]}
