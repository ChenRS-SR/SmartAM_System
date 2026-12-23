"""Live CRPBFM130 image collection, independent of the historical replay and disk storage."""
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event, Lock, RLock, Thread
from uuid import uuid4
import json
import os
import string

import cv2
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel
from image_demo import DEMO_DEVICE, normalize_calibration, rectify, obstructed_or_scanning
from slm_control.native_acquisition import DeviceConfig, NativeAcquisition
from slm_control.acquisition_drivers.config.infrared_config import default_sdk_dir
from slm_control.part_diagnosis import TARGET_PART_ID, REFERENCE_PART_IDS, NORMAL_POWER

router = APIRouter(prefix="/devices/{device_id}/live-capture")
BASE = f"/api/slm/workspace/devices/{DEMO_DEVICE}/live-capture"
CHANNELS = ("CH1", "CH2", "CH3")
LABELS = {
    "normal": ("正常", "normal"),
    "HEW": ("发现缺陷 · 功率过高", "defect"),
    "LEL": ("发现缺陷 · 功率过低", "defect"),
    "review": ("待复核", "review"),
}


class ConnectionSettings(BaseModel):
    rgb1: int = 4
    rgb2: int = 0
    thermal: str = "Optris"
    ir_index: int = 4
    optris_sdk_dir: str = ""
    optris_exe: str = ""
    port: str = "COM7"
    baud: int = 9600
    threshold: float = 0.5
    first_layer: int = 1
    first_at_start: bool = True
    after_lookback_ms: int = 300
    cycle_quiet_s: float = 3.0
    save_data: bool = False
    save_dir: str = ""


class StorageSettings(BaseModel):
    save_data: bool = False
    save_dir: str = ""
    after_lookback_ms: int | None = None
    cycle_quiet_s: float | None = None


class AutomationSettings(BaseModel):
    enabled: bool = False
    part_id: int | None = None
    normal_power: float | None = None


def encode_image(image, raw=False):
    if raw and image.shape[1] > 1400:
        image = cv2.resize(image, (1400, round(image.shape[0] * 1400 / image.shape[1])), interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise RuntimeError("图像编码失败")
    return data.tobytes()


class LiveCapture:
    def __init__(self, factory=NativeAcquisition):
        self.factory = factory
        self.operation = Lock()
        self.auto_gate = Lock()
        self.lock = RLock()
        self.native = None
        self.worker = None
        self.halt = Event()
        self.calibration = None
        self.calibration_revision = ""
        self.calibration_sample = None
        self.run_id = None
        self.folder = None
        self.save_data = False
        self.images = OrderedDict()
        self.pinned = {}
        self.captures = {}
        self.records = {}
        self.rows = []
        self.comparison = None
        self.reviews = []
        self.accepted_at = None
        self.error = ""
        self.processing = False
        self.automation = {"enabled": False, "part_id": None, "normal_power": None, "message": ""}

    def connect(self, settings):
        with self.operation:
            if self.native is not None:
                raise RuntimeError("设备已连接，请先断开")
            options = settings.model_dump()
            if not options["optris_sdk_dir"]:
                options["optris_sdk_dir"] = default_sdk_dir()
            native = self.factory(DeviceConfig(**options))
            native.connect()
            with self.lock:
                self.native = native
                self.calibration = None
                self.calibration_revision = ""
                self.calibration_sample = None
                self.error = ""
                self.halt.clear()
            self.worker = Thread(target=self._consume, args=(native,), daemon=True)
            self.worker.start()

    def start(self, storage):
        from dataclasses import replace
        with self.operation, self.lock:
            native = self.native
            if native is None:
                raise RuntimeError("请先连接相机和振动传感器")
            if native.recording or self.processing or native.pending_groups():
                raise RuntimeError("当前采集仍在运行或处理，请等待结束")
            config = replace(native.config, save_data=storage.save_data,
                             save_dir=storage.save_dir if storage.save_data else "",
                             after_lookback_ms=storage.after_lookback_ms if storage.after_lookback_ms is not None else native.config.after_lookback_ms,
                             cycle_quiet_s=storage.cycle_quiet_s if storage.cycle_quiet_s is not None else native.config.cycle_quiet_s)
            config.validate()
            native.config = config
            folder = native.start_recording()
            self.run_id = uuid4().hex
            self.folder = str(folder) if folder is not None else None
            self.save_data = storage.save_data
            self.images.clear()
            self.pinned.clear()
            self.captures.clear()
            self.records.clear()
            self.rows.clear()
            self.comparison = None
            self.reviews.clear()
            self.accepted_at = None
            self.error = ""
            try:
                self._save_calibration()
            except OSError:
                native.stop_recording()
                raise
            if self.folder:
                Thread(target=self._record_part_snapshots, args=(self.run_id, Path(self.folder)), daemon=True).start()

    def _record_part_snapshots(self, run_id, folder):
        """Poll read-only parameters separately from image processing and saving."""
        from slm_control.manual import manual_parts
        previous = None
        while True:
            with self.lock:
                if run_id != self.run_id or not self.native or not self.native.recording:
                    return
            try:
                response = manual_parts(DEMO_DEVICE)
                snapshot = {"parts": sorted(response["parts"], key=lambda part: part["part_id"]),
                            "powder_amount": response.get("powder_amount")}
            except (HTTPException, OSError, RuntimeError, ValueError):
                snapshot = None
            if snapshot is not None and snapshot != previous:
                with self.lock:
                    if run_id != self.run_id or not self.native or not self.native.recording:
                        return
                    event = {"time": datetime.now().isoformat(timespec="milliseconds"), **snapshot}
                    try:
                        with (folder / "part_parameters.jsonl").open("a", encoding="utf-8") as stream:
                            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
                    except OSError as exc:
                        self.error = f"零件参数记录保存失败：{exc}"
                    else:
                        previous = snapshot
            if self.halt.wait(2):
                return

    def _save_calibration(self):
        if self.folder and self.calibration:
            output = Path(self.folder) / "images" / "CH1" / "output"
            output.mkdir(parents=True, exist_ok=True)
            (output / "calibration_points.json").write_text(
                json.dumps(self.calibration, ensure_ascii=False, indent=2), encoding="utf-8")

    def stop(self):
        with self.operation:
            self.disarm_automation()
            if self.native is not None:
                self.native.stop_recording()

    def disconnect(self):
        with self.operation:
            self.disarm_automation()
            native = self.native
            if native is None:
                return
            native.close()
            self.halt.set()
            if self.worker:
                self.worker.join(timeout=8)
                if self.worker.is_alive():
                    raise RuntimeError("图像处理仍在结束，请稍后再试")
            with self.lock:
                self.native = None
                self.worker = None

    def import_calibration(self, doc):
        with self.operation, self.lock:
            if self.native is None:
                raise RuntimeError("请先连接设备")
            if self.native.recording or self.processing or self.native.pending_groups():
                raise RuntimeError("请先停止采集并等待处理完成，再修改标定")
            images = self.native.snapshot()
            if any(img is None for img in images):
                raise RuntimeError("等待三路实时图像后再导入标定")
            sizes = {ch: tuple(img.shape[1::-1]) for ch, img in zip(CHANNELS, images)}
            self.calibration = normalize_calibration(doc, sizes)
            self.calibration_revision = uuid4().hex[:12]
            # A newly imported calibration applies to the next acquisition task.
            return self.calibration_info()

    def calibration_info(self):
        return {"available": self.calibration is not None, "revision": self.calibration_revision,
                "source": "现场导入标定" if self.calibration is not None else "待导入标定"}

    def disarm_automation(self):
        with self.auto_gate, self.lock:
            self.automation["enabled"] = False

    def configure_automation(self, settings):
        from slm_control.config import SAFE_RANGES
        from slm_control.manual import manual_parts
        if not settings.enabled:
            self.disarm_automation()
            return
        limits = SAFE_RANGES["fill_power"]
        if (settings.part_id != TARGET_PART_ID or settings.normal_power != NORMAL_POWER
                or not limits["min"] <= settings.normal_power <= limits["max"]):
            raise RuntimeError("本次模型仅支持第一块（part_id=0）、正常功率 120 W")
        from slm_control.part_diagnosis import load_part_model
        load_part_model()
        with self.operation, self.auto_gate:
            with self.lock:
                if self.native is None or self.calibration is None:
                    raise RuntimeError("请先连接采集设备并完成现场标定")
            parts = manual_parts(DEMO_DEVICE)["parts"]
            if sum(part["part_id"] == settings.part_id for part in parts) != 1:
                raise RuntimeError("上位机未返回该打印零件，请重新读取")
            self._check_references(parts)
            with self.lock:
                self.automation = {"enabled": True, "part_id": settings.part_id,
                                   "normal_power": settings.normal_power, "message": "自动功率调控已启用"}

    @staticmethod
    def _check_references(parts):
        for part_id in REFERENCE_PART_IDS:
            matches = [part for part in parts if part["part_id"] == part_id]
            if len(matches) != 1 or float(matches[0].get("fill_power") or 0) != NORMAL_POWER:
                raise RuntimeError("第5～8块参照零件须保持正常功率 120 W，请核对上位机")

    def _execute_automatic(self, row):
        from slm_control.manual import manual_parts, ManualRecipeRequest, Recipe, send_manual_parameters
        with self.auto_gate:
            with self.lock:
                if not self.automation["enabled"] or not self.native or not self.native.recording:
                    return
                settings = dict(self.automation)
                if row.get("partId") != settings["part_id"] or settings["part_id"] != TARGET_PART_ID:
                    return
                if not self.comparison or self.comparison["before"]["captureId"] != row["captureId"]:
                    return
                self.comparison.update(controlMode="automatic", status="自动调控中 · 发送激光功率",
                                       autoDetail="正在读取上位机当前参数")
                row["controlStatus"] = self.comparison["status"]
            try:
                parts = manual_parts(DEMO_DEVICE)["parts"]
                self._check_references(parts)
                selected = [part for part in parts if part["part_id"] == settings["part_id"]]
                if len(selected) != 1:
                    raise RuntimeError("已选零件不在当前打印任务中")
                current = Recipe.model_validate(selected[0])
                target = settings["normal_power"]
                if (row["label"] == "HEW" and not current.fill_power > target
                        or row["label"] == "LEL" and not current.fill_power < target):
                    raise RuntimeError("识别结果与上位机当前功率方向不一致，请核对")
                request = ManualRecipeRequest(
                    device_id=DEMO_DEVICE, part_id=settings["part_id"], expected=current,
                    fill_power=target, fill_speed=current.fill_speed, scan_spacing=current.scan_spacing,
                )
                result = send_manual_parameters(request)
                if not result.get("ok"):
                    raise RuntimeError(result.get("message", "上位机参数下发失败"))
                with self.lock:
                    self.comparison.update(autoAccepted=True, autoDetail=f"已受理零件 {settings['part_id']} 的激光功率 {current.fill_power:g} → {target:g} W",
                                           status="自动功率调控已受理 · 等待复检" if row["label"] == "HEW" else "自动功率调控已受理 · 等待当前层重熔")
                    row["controlStatus"] = self.comparison["status"]
                if row["label"] == "HEW":
                    self.note_control()
            except Exception as exc:
                with self.lock:
                    detail = getattr(exc, "detail", str(exc))
                    self.automation["enabled"] = False
                    self.automation["message"] = str(detail)
                    self.comparison.update(status="自动调控待核对", autoDetail=str(detail))
                    row["controlStatus"] = self.comparison["status"]

    def freeze_calibration_frames(self):
        with self.operation, self.lock:
            if self.native is None or self.native.recording:
                raise RuntimeError("请连接设备并停止逐层采集后进行标定")
            frames = self.native.snapshot()
            if any(frame is None for frame in frames):
                raise RuntimeError("等待三路相机实时图像")
            sample_id = uuid4().hex
            images = {ch: encode_image(frame) for ch, frame in zip(CHANNELS[:2], frames[:2])}
            sizes = {ch: list(frame.shape[1::-1]) for ch, frame in zip(CHANNELS[:2], frames[:2])}
            self.calibration_sample = (sample_id, images)
            return {"id": sample_id, "channels": {
                ch: {"size": sizes[ch], "url": f"{BASE}/calibration/sample/{sample_id}/{ch}"}
                for ch in sizes
            }}

    def calibration_frame(self, sample_id, channel):
        with self.lock:
            if self.calibration_sample and self.calibration_sample[0] == sample_id:
                return self.calibration_sample[1].get(channel)
        return None

    def _consume(self, native):
        while not self.halt.is_set() or not native.groups.empty():
            group = native.take()
            if group is None:
                self.halt.wait(.03)
                continue
            with self.lock:
                self.processing = True
                run_id = self.run_id
                doc = self.calibration
            try:
                if run_id:
                    self._process_group(run_id, group, doc)
            except Exception as exc:
                with self.lock:
                    self.error = f"图像处理失败：{exc}"
            finally:
                native.groups.task_done()
                with self.lock:
                    self.processing = False

    def _process_group(self, run_id, group, doc):
        phase, layer = group["phase"], group["layer"]
        capture_id = uuid4().hex[:16]
        raw = [frame[1] for frame in group["frames"]]
        corrected = None
        detail = ""
        if doc is not None:
            try:
                corrected = [rectify(img, ch, doc) for img, ch in zip(raw, CHANNELS)]
            except (ValueError, RuntimeError, HTTPException, cv2.error) as exc:
                detail = f"矫正失败：{getattr(exc, 'detail', str(exc))}"
        encoded = {(ch, "raw"): encode_image(img, raw=True) for ch, img in zip(CHANNELS, raw)}
        if corrected is not None:
            encoded.update({(ch, "corrected"): encode_image(img) for ch, img in zip(CHANNELS, corrected)})
        image_base = f"{BASE}/images/{run_id}/{capture_id}"
        capture = {"id": capture_id, "layer": layer, "phase": phase, "time": group["trigger_time"],
                   "corrected": corrected is not None, "base": image_base,
                   "channelDeltaMs": group.get("channel_delta_ms")}
        row = None
        new_defect = False
        if phase == "after":
            label, confidence = "review", None
            elapsed_ms = None
            if corrected is None:
                detail = detail or "待导入现场标定，功率识别暂停"
            elif obstructed_or_scanning(cv2.cvtColor(corrected[0], cv2.COLOR_BGR2GRAY)):
                detail = "熔化后图像可能存在刮刀遮挡或扫描亮斑，待复核"
            else:
                try:
                    from slm_control.part_diagnosis import classify_part
                    result = classify_part(corrected[:2])
                    label, confidence = result["label"], result["confidence"]
                    elapsed_ms = result.get("elapsed_ms")
                    detail = {"HEW": "恢复正常功率", "LEL": "恢复正常功率并按现场条件重熔",
                              "review": "模型置信度不足，待复核"}.get(label, "正常打印")
                except (ImportError, RuntimeError, ValueError, OSError) as exc:
                    detail = f"功率识别暂不可用：{exc}"
            status, kind = LABELS.get(label, LABELS["review"])
            row = {
                "layer": layer, "time": group["trigger_time"], "label": label, "confidence": confidence,
                "status": status if confidence is not None else "图像待复核",
                "kind": kind, "detail": detail, "controlStatus": "", "source": "live-capture",
                "image": f"{image_base}/CH1/corrected" if confidence is not None and ("CH1", "corrected") in encoded else None,
                "captureId": capture_id, "partId": TARGET_PART_ID, "inferenceMs": elapsed_ms,
            }
            offsets = group.get("channel_delta_ms")
            if offsets:
                row["evidenceTime"] = (datetime.fromisoformat(row["time"]) +
                                       timedelta(milliseconds=min(offsets))).isoformat(timespec="milliseconds")

        with self.lock:
            if run_id != self.run_id:
                return
            self.images[capture_id] = encoded
            self.captures[phase] = capture
            recorded = self.records.setdefault(layer, {"layer": layer, "start": group["trigger_time"], "phases": []})
            if phase not in recorded["phases"]:
                recorded["phases"].append(phase)
            if row is not None:
                self.rows.append(row)
                new_defect = self._update_comparison(row, encoded)
            while len(self.images) > 12:
                current_ids = {capture["id"] for capture in self.captures.values()}
                expired = next(key for key in self.images if key not in current_ids)
                self.images.pop(expired)
        if new_defect:
            self._execute_automatic(row)

    def _update_comparison(self, row, encoded):
        new_defect = False
        if row["kind"] == "defect" and row["image"] and (not self.comparison or self.comparison["after"]):
            if self.comparison:
                self.reviews.append(self.comparison)
                # A bounded memory history of completed comparisons.
                if len(self.reviews) > 12:
                    old = self.reviews.pop(0)
                    for item in (old["before"], old["after"]):
                        self.pinned.pop(item["captureId"], None)
            self.comparison = {"before": dict(row), "after": None, "active": True, "status": "发现缺陷 · 等待调控"}
            self.pinned[row["captureId"]] = {("CH1", "corrected"): encoded[("CH1", "corrected")]}
            self.accepted_at = None
            row["controlStatus"] = "发现缺陷 · 等待调控"
            new_defect = True
        if self.comparison and self.comparison["active"] and self.accepted_at:
            if row["layer"] > self.comparison["before"]["layer"] and row.get("evidenceTime", row["time"]) > self.accepted_at:
                row["controlStatus"] = "调控中 · 等待复检"
                if row["label"] == "normal" and row["image"]:
                    row["controlStatus"] = "调控成功（图像复检）"
                    self.comparison.update(after=dict(row), active=False, status=row["controlStatus"])
                    self.pinned[row["captureId"]] = {("CH1", "corrected"): encoded[("CH1", "corrected")]}
        return new_defect

    def note_control(self):
        with self.lock:
            if not self.native or not self.native.recording or not self.comparison or not self.comparison["active"]:
                return False
            self.accepted_at = datetime.now().isoformat(timespec="milliseconds")
            self.comparison["status"] = "自动调控中 · 等待复检" if self.comparison.get("autoAccepted") else "调控中 · 等待复检"
            for row in reversed(self.rows):
                if row["captureId"] == self.comparison["before"]["captureId"]:
                    row["controlStatus"] = self.comparison["status"]
                    break
            return True

    def note_parameter_accepted(self):
        """Record the receipt while the operator completes the remaining actions."""
        with self.lock:
            if not self.native or not self.native.recording or not self.comparison or not self.comparison["active"]:
                return False
            if self.accepted_at:
                return False
            self.comparison["status"] = "参数已受理 · 等待现场操作完成"
            for row in reversed(self.rows):
                if row["captureId"] == self.comparison["before"]["captureId"]:
                    row["controlStatus"] = self.comparison["status"]
                    break
            return True

    def record_parameter_change(self, part_id, previous, target, steps):
        """Record successful platform writes with their actual per-part ACK time."""
        with self.lock:
            if not self.native or not self.native.recording:
                return
            if self.folder:
                event = {"time": datetime.now().isoformat(timespec="milliseconds"),
                         "part_id": part_id, "previous": previous, "target": target, "steps": steps}
                try:
                    with (Path(self.folder) / "parameter_changes.jsonl").open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(event, ensure_ascii=False) + "\n")
                except OSError as exc:
                    self.error = f"参数记录保存失败：{exc}"
            if part_id == TARGET_PART_ID and steps.get("fill_params") and previous["fill_power"] != target["fill_power"]:
                self.note_parameter_accepted()

    def status(self):
        with self.lock:
            native = self.native
            connected = native is not None
            fresh, magnitude, running, state = native.status() if connected else ([False]*3, None, False, "")
            if native is not None:
                while not native.errors.empty():
                    self.error = native.errors.get_nowait()
            available = set(self.images) | set(self.pinned)
            rows = [{**row, "image": row["image"] if row["captureId"] in available else None} for row in self.rows]
            records = [{"layer": item["layer"], "start": item["start"],
                        "images": 3*len(item["phases"]), "imageTotal": 6,
                        "complete": len(item["phases"]) == 2,
                        "state": "图像完整" if len(item["phases"]) == 2 else "接入中"}
                       for item in list(self.records.values())[-6:][::-1]]
            return {
                "connected": connected, "fresh": fresh, "vibration": magnitude, "running": running,
                "motionState": state, "runId": self.run_id, "folder": self.folder,
                "saveData": self.save_data, "error": self.error, "processing": self.processing,
                "pending": bool(native and native.pending_groups()),
                "calibration": self.calibration_info(), "captures": dict(self.captures),
                "rows": rows, "records": records, "comparison": self.comparison, "reviews": list(self.reviews),
                "settings": vars(native.config) if connected else None,
                "automation": dict(self.automation),
            }

    def image(self, run_id, capture_id, channel, view):
        with self.lock:
            if run_id != self.run_id:
                return None
            return self.images.get(capture_id, {}).get((channel, view)) or self.pinned.get(capture_id, {}).get((channel, view))

    def preview(self, channel, view):
        if channel not in CHANNELS or view not in ("raw", "corrected"):
            raise HTTPException(404, "未知图像通道")
        with self.lock:
            if self.native is None:
                raise HTTPException(409, "请先连接采集设备")
            frame = self.native.snapshot()[CHANNELS.index(channel)]
            calibration = self.calibration
        if frame is None:
            raise HTTPException(503, "当前通道尚无实时图像")
        if view == "corrected":
            if calibration is None:
                raise HTTPException(409, "请先导入标定")
            frame = rectify(frame, channel, calibration)
        return encode_image(frame, raw=view == "raw")



live = LiveCapture()


def require_device(device_id):
    if device_id != DEMO_DEVICE:
        raise HTTPException(404, "当前设备没有绑定现场采集模块")


def action(device_id, fn, *args):
    require_device(device_id)
    try:
        fn(*args)
    except (ValueError, RuntimeError, OSError, ImportError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return live.status()


@router.get("/status")
def capture_status(device_id: str):
    require_device(device_id)
    return live.status()


@router.post("/connect")
def connect(device_id: str, request: ConnectionSettings):
    return action(device_id, live.connect, request)


@router.post("/automation")
def automation(device_id: str, request: AutomationSettings):
    return action(device_id, live.configure_automation, request)


@router.post("/start")
def start(device_id: str, request: StorageSettings):
    return action(device_id, live.start, request)


@router.post("/stop")
def stop(device_id: str):
    return action(device_id, live.stop)


@router.post("/disconnect")
def disconnect(device_id: str):
    return action(device_id, live.disconnect)


@router.post("/calibration")
def calibration(device_id: str, doc: dict):
    return action(device_id, live.import_calibration, doc)


@router.post("/calibration/sample")
def calibration_sample(device_id: str):
    require_device(device_id)
    try:
        return live.freeze_calibration_frames()
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/calibration/sample/{sample_id}/{channel}")
def calibration_sample_image(device_id: str, sample_id: str, channel: str):
    require_device(device_id)
    data = live.calibration_frame(sample_id, channel)
    if data is None:
        raise HTTPException(404, "标定图像已更新，请重新取图")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/confirm-adjustment")
def confirm_adjustment(device_id: str):
    require_device(device_id)
    if not live.note_control():
        raise HTTPException(409, "当前没有等待现场调控的异常")
    return live.status()


@router.get("/images/{run_id}/{capture_id}/{channel}/{view}")
def capture_image(device_id: str, run_id: str, capture_id: str, channel: str, view: str):
    require_device(device_id)
    data = live.image(run_id, capture_id, channel, view)
    if data is None:
        raise HTTPException(404, "当前图像已释放或尚未采集")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/preview/{channel}")
def capture_preview(device_id: str, channel: str, view: str = "raw"):
    require_device(device_id)
    return Response(live.preview(channel, view), media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})




@router.get("/directories")
def directories(device_id: str, path: str = ""):
    require_device(device_id)
    if not path:
        roots = [str(Path(f"{letter}:/")) for letter in string.ascii_uppercase if Path(f"{letter}:/").is_dir()] if os.name == "nt" else ["/"]
        return {"path": "", "parent": None, "folders": [{"name": root, "path": root} for root in roots]}
    directory = Path(path)
    if not directory.is_absolute() or not directory.is_dir():
        raise HTTPException(422, "请选择存在的绝对目录")
    try:
        folders = [{"name": entry.name, "path": str(entry)}
                   for entry in sorted(directory.iterdir(), key=lambda p: p.name.casefold()) if entry.is_dir()]
    except OSError as exc:
        raise HTTPException(403, f"无法读取该目录：{exc}") from exc
    return {"path": str(directory), "parent": str(directory.parent) if directory.parent != directory else "",
            "folders": folders}
