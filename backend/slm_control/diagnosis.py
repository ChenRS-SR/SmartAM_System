"""Power-state classifier from the validated standalone SmartAM SLM workbench."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from threading import Lock

import cv2
import numpy as np
from PIL import Image, ImageOps

MODEL_DIR = Path(__file__).resolve().parents[1] / "inference_models" / "slm-control"
LABELS = ("normal", "HEW", "LEL")
CONFIDENCE = .8
_model = None
_lock = Lock()


class PowerClassifier:
    def __init__(self):
        import torch

        metadata = json.loads((MODEL_DIR / "model_metadata.json").read_text(encoding="utf-8"))
        path = MODEL_DIR / "model.ts"
        if hashlib.sha256(path.read_bytes()).hexdigest() != metadata.get("sha256"):
            raise RuntimeError("功率识别模型校验失败")
        if metadata.get("classes") != list(LABELS):
            raise RuntimeError("功率识别模型类别不匹配")
        self.torch = torch
        self.net = torch.jit.load(str(path), map_location="cpu").eval()
        self.mean = torch.tensor([.485, .456, .406])
        self.std = torch.tensor([.229, .224, .225])
        with torch.inference_mode():
            self.net(torch.zeros(1, 3, 3, 224, 224))

    def predict(self, images):
        if len(images) != 3 or any(np.std(im[::8, ::8].astype("float32").mean(2)) <= 1 for im in images):
            raise ValueError("三通道打印后图像缺失或近乎空白")
        padded = [
            np.asarray(ImageOps.pad(Image.fromarray(cv2.cvtColor(im, cv2.COLOR_BGR2RGB)),
                                    (224, 224), method=Image.Resampling.BILINEAR))
            for im in images
        ]
        t = self.torch
        with t.inference_mode():
            x = t.from_numpy(np.stack(padded)).float()
            x = ((x / 255 - self.mean) / self.std).permute(0, 3, 1, 2).unsqueeze(0).contiguous()
            values = self.net(x).softmax(1)[0].tolist()
        if not np.isfinite(values).all():
            raise ValueError("模型输出无效")
        scores = dict(zip(LABELS, values))
        confidence = max(values)
        return {
            "label": max(scores, key=scores.get) if confidence >= CONFIDENCE else "review",
            "confidence": confidence,
            "scores": scores,
            "model": "SLM 三通道功率异常识别",
            "phase": "after",
        }


def classify_power(images):
    global _model
    with _lock:
        if _model is None:
            _model = PowerClassifier()
        return _model.predict(images)
