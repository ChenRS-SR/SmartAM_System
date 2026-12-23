"""Manual SLM recipe requests, independent of the legacy feedback/continue protocol."""
from __future__ import annotations

import math
import os
from threading import Lock
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

from .api_client import SLMApiClient
from .config import API_BASE_URL, SAFE_RANGES

router = APIRouter(prefix="/manual")
RECIPE_KEYS = ("fill_power", "fill_speed", "scan_spacing")
_send_lock = Lock()


class Recipe(BaseModel):
    fill_power: float = Field(gt=0, allow_inf_nan=False)
    fill_speed: float = Field(gt=0, allow_inf_nan=False)
    scan_spacing: float = Field(gt=0, allow_inf_nan=False)


class ManualRecipeRequest(Recipe):
    device_id: str
    part_id: int = Field(ge=0)
    expected: Recipe
    powder_amount: float | None = Field(default=None, gt=0, allow_inf_nan=False)


def bound_device():
    # The existing real CRPBFM130 card is the field interface target.
    return os.getenv("SLM_MANUAL_DEVICE_ID", "huake-crpbfm130-real").strip()


def require_binding(device_id: str):
    if not bound_device() or device_id != bound_device():
        raise HTTPException(409, "当前设备尚未绑定现场上位机")


@router.get("/config")
def manual_config(device_id: str) -> dict[str, Any]:
    enabled = bool(bound_device()) and device_id == bound_device()
    return {
        "device_id": device_id,
        "bound": enabled,
        "api_base_url": API_BASE_URL if enabled else None,
        "safe_ranges": {key: SAFE_RANGES[key] for key in RECIPE_KEYS},
        "actions": {"remelt": False, "recoat": False, "stop": False},
    }


def live_parts(client: SLMApiClient):
    parts = client.get_parts()
    if client.offline or client.parts_fallback:
        raise HTTPException(503, "上位机离线，无法读取真实打印参数")
    if not isinstance(parts, list):
        raise HTTPException(502, "上位机零件列表格式异常")
    return [p for p in parts if isinstance(p, dict) and type(p.get("part_id")) is int]


@router.get("/parts")
def manual_parts(device_id: str):
    require_binding(device_id)
    client = SLMApiClient()
    parts = live_parts(client)
    return {"parts": parts, "count": len(parts), "powder_amount": client.powder_amount}


def matches(a: Recipe, b: Recipe):
    return all(math.isclose(getattr(a, key), getattr(b, key), rel_tol=1e-6, abs_tol=1e-7)
               for key in RECIPE_KEYS)


@router.post("/parameters")
def send_manual_parameters(req: ManualRecipeRequest):
    """Only send parameter changes through the known HTTP endpoints."""
    require_binding(req.device_id)
    target = Recipe(**req.model_dump(include=set(RECIPE_KEYS)))
    for key in RECIPE_KEYS:
        value = getattr(target, key)
        limit = SAFE_RANGES[key]
        if not limit["min"] <= value <= limit["max"]:
            raise HTTPException(422, f"{limit['description']}超出配置范围")

    with _send_lock:
        client = SLMApiClient()
        found = [part for part in live_parts(client) if part["part_id"] == req.part_id]
        if len(found) != 1:
            raise HTTPException(409, "未找到唯一的目标打印件，请重新读取参数")
        try:
            current = Recipe.model_validate(found[0])
        except ValidationError as exc:
            raise HTTPException(502, "上位机未提供完整的当前工艺参数") from exc
        if not matches(current, req.expected):
            raise HTTPException(409, "当前工艺参数已变化，请重新读取后再发送")

        steps = {}
        if not matches(current, target):
            steps["fill_params"] = client.set_fill_params(
                req.part_id, target.fill_power, target.fill_speed, target.scan_spacing
            )
            if not steps["fill_params"]:
                return {"ok": False, "steps": steps, "message": "填充参数未收到成功回执，请核对实际设备状态"}
            if req.device_id == "huake-crpbfm130-real":
                from live_capture import live
                live.record_parameter_change(req.part_id, current.model_dump(), target.model_dump(), dict(steps))
        if req.powder_amount is not None:
            steps["powder_amount"] = client.set_powder_amount(req.powder_amount)
            if not steps["powder_amount"]:
                return {"ok": False, "steps": steps, "message": "铺粉量未收到成功回执，请核对已受理的参数及实际设备状态"}
            if req.device_id == "huake-crpbfm130-real":
                from live_capture import live
                live.record_parameter_change(req.part_id, current.model_dump() if not steps.get("fill_params") else target.model_dump(),
                                             {**target.model_dump(), "powder_amount": req.powder_amount}, {"powder_amount": True})
        if not steps:
            return {"ok": False, "steps": {}, "message": "没有需要发送的参数变化"}
        return {"ok": True, "steps": steps, "message": "上位机已受理参数，实际生效层需现场核对"}
