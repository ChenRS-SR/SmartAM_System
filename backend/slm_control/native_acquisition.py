"""Direct acquisition of the three cameras and the WTVB02-485 sensor.

Bundled hardware drivers are loaded on explicit connection.
All accepted layer groups use the same normalized phases as recorded replay.
"""
from dataclasses import dataclass, field
from collections import deque
from datetime import datetime
from pathlib import Path
from queue import Queue, Empty, Full
from threading import Event, Lock, Thread
from time import monotonic
import csv
import json
import math

import cv2
import numpy as np

from .acquisition_drivers.config.infrared_config import default_sdk_dir


@dataclass(frozen=True)
class DeviceConfig:
    rgb1: int = 0
    rgb2: int = 2
    thermal: str = "Optris"
    ir_index: int = 4
    optris_sdk_dir: str = field(default_factory=default_sdk_dir)
    optris_exe: str = ""
    port: str = "COM3"
    baud: int = 9600
    threshold: float = .05
    first_at_start: bool = True
    after_lookback_ms: int = 300
    cycle_quiet_s: float = 3.0
    first_layer: int = 1
    save_dir: str = ""
    save_data: bool = False

    def validate(self):
        indices = [self.rgb1, self.rgb2]
        if self.thermal == "USB":
            indices.append(self.ir_index)
        if len(set(indices)) != len(indices) or min(indices) < 0:
            raise ValueError("相机索引必须为不同的非负整数")
        if self.thermal not in ("Optris", "USB"):
            raise ValueError("请选择 Optris 或 USB 红外摄像头")
        if not self.port.strip() or self.baud <= 0:
            raise ValueError("请输入有效的串口和波特率")
        if not math.isfinite(self.threshold) or self.threshold <= 0 or self.first_layer < 0:
            raise ValueError("振动阈值必须为正数，起始层号不得为负数")
        if not 0 <= self.after_lookback_ms <= 1000:
            raise ValueError("熔化后提前取帧时间应为 0～1000 毫秒")
        if not math.isfinite(self.cycle_quiet_s) or not 1.5 <= self.cycle_quiet_s <= 60:
            raise ValueError("层间静止判定应为 1.5～60 秒")
        if self.save_data and (not self.save_dir or not Path(self.save_dir).is_absolute() or not Path(self.save_dir).is_dir()):
            raise ValueError("请选择采集保存目录")


class LayerTrigger:
    """Identify each recoater round trip using the long printing interval."""
    def __init__(self, threshold, first_at_start=False, cycle_quiet_s=3.0):
        self.threshold = threshold
        self.first_at_start = first_at_start
        self.cycle_quiet_s = cycle_quiet_s
        self.state = "waiting_quiet"
        self.quiet_since = None
        self.skipped_cycle = False

    def _begin_motion(self):
        self.state = "first_motion"
        self.quiet_since = None
        return "after" if self.first_at_start else None

    def update(self, magnitude, now):
        moving = magnitude > self.threshold
        self.skipped_cycle = False
        quiet_time = now - self.quiet_since if self.quiet_since is not None else 0
        if self.state == "waiting_quiet":
            if moving:
                if self.quiet_since is not None and quiet_time >= self.cycle_quiet_s:
                    return self._begin_motion()
                self.quiet_since = None
            elif self.quiet_since is None:
                self.quiet_since = now
            elif quiet_time >= self.cycle_quiet_s:
                self.state = "idle"
        elif self.state == "idle" and moving:
            return self._begin_motion()
        elif self.state == "first_motion":
            if moving:
                if self.quiet_since is not None and quiet_time >= self.cycle_quiet_s:
                    self.skipped_cycle = True
                    return self._begin_motion()
                if self.quiet_since is not None and quiet_time >= .15:
                    self.state = "second_motion"
                self.quiet_since = None
            elif self.quiet_since is None:
                self.quiet_since = now
                if not self.first_at_start:
                    return "after"
            elif quiet_time >= .15:
                self.state = "between_motions"
        elif self.state == "between_motions" and moving:
            if quiet_time >= self.cycle_quiet_s:
                self.skipped_cycle = True
                return self._begin_motion()
            self.state = "second_motion"
            self.quiet_since = None
        elif self.state == "second_motion" and not moving:
            self.state = "waiting_quiet"
            self.quiet_since = now
            return "before"
        return None


def real_devices(config):
    """Open explicitly selected devices, rejecting driver fallback indices."""
    from .acquisition_drivers.devices.camera import CameraDevice, USBThermalCameraDevice
    from .acquisition_drivers.devices.vibration import VibrationDevice
    from .acquisition_drivers.config.camera_config import CAMERA_CONFIG

    class TrackedVibration(VibrationDevice):
        def __init__(self):
            super().__init__()
            self.sample = None

        def processData(self, length):
            complete = self.statReg == 0x3A and length == 26
            super().processData(length)
            if complete and self.optimizer is not None:
                data = self.optimizer.read_all_sensor_data()
                if data:
                    data["temperature"] = self.get("64")
                    self.sample = (monotonic(), data, self.optimizer.calculate_vibration_magnitude(data))

    devices = []
    try:
        for index, name in ((config.rgb1, "CH1 主摄像头"), (config.rgb2, "CH2 副摄像头")):
            camera = CameraDevice(index, name)
            devices.append(camera)
            # Use the original resolution/FPS parameters, but only open the requested index.
            for backend in (cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY):
                cap = cv2.VideoCapture(index, backend)
                if cap.isOpened():
                    cap.set(cv2.CAP_PROP_FPS, CAMERA_CONFIG["fps"])
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAMERA_CONFIG["capture_width"])
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAMERA_CONFIG["capture_height"])
                    ok, frame = cap.read()
                    if ok and frame is not None:
                        camera.camera, camera.is_connected = cap, True
                        break
                cap.release()
            if not camera.is_connected:
                raise RuntimeError(f"{name} 索引 {index} 连接失败")
        if config.thermal == "Optris":
            from .acquisition_drivers.devices.infrared import OptrisConnectSDK
            thermal = OptrisConnectSDK(sdk_path=config.optris_sdk_dir, pix_exe=config.optris_exe)
            devices.append(thermal)
            # PIX Connect IPC must initialize on the same thread that polls frames.
        else:
            thermal = USBThermalCameraDevice(config.ir_index)
            devices.append(thermal)
            if not thermal.connect():
                raise RuntimeError(f"CH3 USB 索引 {config.ir_index} 连接失败")
        sensor = TrackedVibration()
        devices.append(sensor)
        sensor.serialConfig.portName = config.port
        sensor.serialConfig.baud = config.baud
        if not sensor.start_monitoring():
            raise RuntimeError(f"振动传感器 {config.port} 连接失败")
        return devices
    except Exception:
        for device in reversed(devices):
            try:
                device.disconnect()
            except Exception:
                pass
        raise


class NativeAcquisition:
    def __init__(self, config, factory=real_devices):
        config.validate()
        self.config = config
        self.factory = factory
        self.devices = []
        self.halt = Event()
        self.lock = Lock()
        self.frames = [None] * 3
        # Keep a bounded, subsampled history of full-resolution frames so that
        # the recoater's vibration can trigger retrieval from before it moved.
        self.frame_history = [deque(maxlen=16) for _ in range(3)]
        self.sample = None
        self.threads = []
        self.jobs = Queue(maxsize=32)
        self.captures = Queue(maxsize=4)
        self.groups = Queue(maxsize=16)
        self.errors = Queue()
        self.recording = False
        self.failed = False
        self.folder = None
        self.layer = config.first_layer
        self.trigger = LayerTrigger(config.threshold, config.first_at_start, config.cycle_quiet_s)
        self.written = 0

    def connect(self):
        self.devices = self.factory(self.config)
        for i in range(3):
            self._launch(self._camera_loop, i)
        self._launch(self._collector_loop)
        self._launch(self._writer_loop)
        self._launch(self._sensor_loop)
        return self

    def _launch(self, target, *args):
        thread = Thread(target=target, args=args, daemon=True)
        self.threads.append(thread)
        thread.start()

    def _fault(self, detail):
        with self.lock:
            if not self.failed:
                self.errors.put(str(detail))
            self.failed = True
            self.recording = False

    def _camera_loop(self, i):
        device = self.devices[i]
        last_id = None
        optris = i == 2 and self.config.thermal == "Optris"
        try:
            if optris and not device.initialize():
                raise RuntimeError(device.last_error)
            while not self.halt.is_set():
                thermal = None
                if optris:
                    f = device.get_latest_frame()
                    if not device.device_connected:
                        raise RuntimeError(device.last_error)
                    if f is None or f["frame_id"] == last_id:
                        self.halt.wait(.02)
                        continue
                    last_id = f["frame_id"]
                    thermal = {**f, "frame": f["frame"].copy()}
                    image = device._colorize(thermal["frame"], f["temp_min"], f["temp_max"])
                else:
                    # No automatic reconnect to a different camera index.
                    ok, image = device.camera.read()
                    if not ok:
                        image = None
                    elif device.rotate_180:
                        image = cv2.rotate(image, cv2.ROTATE_180)
                if image is not None and image.ndim == 3 and image.shape[2] == 3:
                    with self.lock:
                        frame = (monotonic(), image, thermal)
                        self.frames[i] = frame
                        history = self.frame_history[i]
                        if not history or frame[0] - history[-1][0] >= .08:
                            history.append(frame)
                self.halt.wait(.015)
        except Exception as exc:
            self._fault(f"CH{i+1} 读取失败：{exc}")
        finally:
            if optris:
                device.disconnect()

    def _sensor_loop(self):
        sensor = self.devices[3]
        last = None
        try:
            while not self.halt.wait(.015):
                sample = sensor.sample
                now = monotonic()
                if not sensor.isOpen:
                    self._fault("振动传感器串口已断开")
                    return
                with self.lock:
                    recording = self.recording
                    if sample and sample[0] != last:
                        self.sample = sample
                        last = sample[0]
                        if recording:
                            self._on_sample(sample)
                    elif recording and (sample is None or now - sample[0] > 1.5):
                        raise RuntimeError("振动传感器超过 1.5 秒无新数据，层计数已暂停")
                    if recording and any(f is None or now - f[0] > 1.5 for f in self.frames):
                        raise RuntimeError("相机超过 1.5 秒无新图像，层计数已暂停")
        except Exception as exc:
            self._fault(exc)

    def _on_sample(self, sample):
        now, data, magnitude = sample
        phase = self.trigger.update(magnitude, now)
        if self.trigger.skipped_cycle:
            self.layer += 1
        if self.folder is not None:
            self._enqueue(("vibration", self.folder, datetime.now().isoformat(timespec="milliseconds"),
                           self.layer, self.trigger.state, magnitude, dict(data)))
        if phase:
            try:
                self.captures.put_nowait((self.folder, self.layer, phase, datetime.now(), now))
            except Full:
                raise RuntimeError("相机触发队列已满，已停止记录")
            if phase == "before":
                self.layer += 1

    def _collector_loop(self):
        while not self.halt.is_set() or not self.captures.empty():
            try:
                request = self.captures.get(timeout=.1)
            except Empty:
                continue
            try:
                self._collect(request)
            except Exception as exc:
                self._fault(f"触发图像采集失败：{exc}")
            finally:
                self.captures.task_done()

    def _collect(self, request):
        folder, layer, phase, stamp, tick = request
        selected = [None] * 3
        deadline = tick + .75
        if phase == "after" and self.config.first_at_start:
            target = tick - self.config.after_lookback_ms / 1000
            with self.lock:
                for i, history in enumerate(self.frame_history):
                    candidates = [frame for frame in history if target - .35 <= frame[0] <= target]
                    latest = self.frames[i]
                    if latest is not None and target - .35 <= latest[0] <= target:
                        candidates.append(latest)
                    if candidates:
                        selected[i] = max(candidates, key=lambda frame: frame[0])
            if not all(frame is not None for frame in selected):
                raise RuntimeError(f"第 {layer} 层振动前图像缓存不足，无法确认无遮挡熔化后图像")
        # The powder-bed capture still waits for the first fresh frames after
        # the second vibration ends; it is never taken from the pre-scan buffer.
        while True:
            with self.lock:
                for i, frame in enumerate(self.frames):
                    if selected[i] is None and frame is not None and tick <= frame[0] <= deadline:
                        selected[i] = frame
            if all(f is not None for f in selected):
                frames = tuple(selected)
                # Deliver to recognition immediately, independently of optional disk writing.
                try:
                    self.groups.put_nowait({
                        "layer": layer, "phase": phase, "trigger_time": stamp.isoformat(timespec="milliseconds"),
                        "frames": frames, "channel_delta_ms": [round((f[0]-tick)*1000, 1) for f in frames],
                    })
                except Full:
                    raise RuntimeError("实时图像处理队列已满，已停止采集")
                if folder is not None:
                    self._enqueue(("group", folder, layer, phase, stamp, tick, frames))
                return
            if monotonic() >= deadline or self.halt.is_set():
                raise RuntimeError(f"第 {layer} 层 {phase} 三通道未在 0.75 秒内取得新帧")
            self.halt.wait(.005)

    def _enqueue(self, job):
        try:
            self.jobs.put_nowait(job)
        except Full:
            raise RuntimeError("采集写盘队列已满，已停止记录，请检查磁盘速度")

    def _writer_loop(self):
        while not self.halt.is_set() or not self.jobs.empty():
            try:
                job = self.jobs.get(timeout=.1)
            except Empty:
                continue
            try:
                if job[0] == "vibration":
                    _, folder, stamp, layer, state, magnitude, data = job
                    with (folder/"csv_data/vibration_data.csv").open("a", newline="", encoding="utf-8") as out:
                        writer = csv.writer(out)
                        writer.writerow([stamp, *[data.get(k) for k in DATA_KEYS], magnitude])
                else:
                    self._write_group(*job[1:])
            except Exception as exc:
                self._fault(f"采集文件写入失败：{exc}")
            finally:
                self.jobs.task_done()

    def _write_group(self, folder, layer, phase, stamp, tick, frames):
        # Preserve the original acquisition naming convention for later replay.
        token = "before" if phase == "after" else "after"
        name = f"L{layer:04d}_{token}_{stamp.strftime('%Y%m%d_%H%M%S_%f')[:-3]}"
        paths = []
        for i, (_, img, _) in enumerate(frames, 1):
            path = folder/"images"/f"CH{i}"/(name+".png")
            ok, buf = cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            if not ok:
                raise RuntimeError(f"CH{i} 编码失败")
            buf.tofile(path)
            paths.append(path)
        thermal = frames[2][2]
        if thermal is not None:
            metadata = {
                "timestamp": stamp.isoformat(), "frame_id": thermal.get("frame_id"),
                "temp_min": thermal["temp_min"], "temp_max": thermal["temp_max"],
                "temp_avg": thermal["temp_avg"], "width": thermal["frame"].shape[1],
                "height": thermal["frame"].shape[0],
            }
            np.savez_compressed(folder/"images/CH3_Data"/(name+".npz"),
                                thermal_data=thermal["frame"], data_type="thermal_snapshot", metadata=metadata)
        group = dict(layer=layer, phase=phase, paths=list(map(str, paths)),
                     trigger_time=stamp.isoformat(timespec="milliseconds"),
                     channel_delta_ms=[round((f[0]-tick)*1000, 1) for f in frames])
        with (folder/"groups.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(group, ensure_ascii=False)+"\n")
        with (folder/"csv_data/main_data.csv").open("a", newline="", encoding="utf-8") as out:
            csv.writer(out).writerow([
                layer, stamp.strftime("%Y%m%d_%H%M%S_%f")[:-3],
                "powder_before" if phase == "after" else "powder_after",
                *[path.name for path in paths], name+".npz" if thermal is not None else "",
                thermal["temp_min"] if thermal is not None else "",
                thermal["temp_max"] if thermal is not None else "", "", "", "", "",
            ])
        self.written += 1

    def status(self):
        now = monotonic()
        with self.lock:
            fresh = [f is not None and now - f[0] <= 1.5 for f in self.frames]
            sample = self.sample
            return fresh, (sample[2] if sample and now-sample[0] <= 1.5 else None), self.recording, self.trigger.state

    def snapshot(self):
        with self.lock:
            now = monotonic()
            return [f[1] if f is not None and now-f[0] <= 1.5 else None for f in self.frames]

    def start_recording(self):
        fresh, magnitude, _, _ = self.status()
        if self.failed or not all(fresh) or magnitude is None:
            raise RuntimeError("设备尚未全部提供有效实时数据，请检查连接或重新连接")
        if magnitude > self.config.threshold:
            raise RuntimeError("请在刮刀静止且下一次运动尚未开始时启动采集")
        with self.lock:
            if self.recording:
                return self.folder
            if self.failed:
                raise RuntimeError("采集设备故障，请重新连接")
            if self.captures.unfinished_tasks or self.jobs.unfinished_tasks or not self.groups.empty():
                raise RuntimeError("上一轮采集尚有待保存或待诊断的图像")
            self.folder = None
            if self.config.save_data:
                self.folder = Path(self.config.save_dir)/("vibration_recording_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
                for ch in ("CH1","CH2","CH3","CH3_Data"):
                    (self.folder/"images"/ch).mkdir(parents=True, exist_ok=True)
                (self.folder/"csv_data").mkdir()
                for name, header in (
                    ("vibration_data.csv", ["timestamp",*DATA_KEYS,"magnitude"]),
                    ("main_data.csv", ["layer","timestamp","trigger_type","image_name_CH1","image_name_CH2",
                                       "thermal_name_CH3","thermal_data_npz","thermal_temp_min","thermal_temp_max",
                                       "layer_thickness","fill_spacing","fill_speed","fill_power"])):
                    with (self.folder/"csv_data"/name).open("w", newline="", encoding="utf-8") as out:
                        csv.writer(out).writerow(header)
                (self.folder/"acquisition_config.json").write_text(json.dumps(vars(self.config),ensure_ascii=False,indent=2),encoding="utf-8")
            self.layer = self.config.first_layer
            self.trigger = LayerTrigger(self.config.threshold, self.config.first_at_start, self.config.cycle_quiet_s)
            self.written = 0
            self.recording = True
            return self.folder

    def stop_recording(self):
        with self.lock:
            self.recording = False

    def take(self):
        try:
            return self.groups.get_nowait()
        except Empty:
            return None

    def pending_groups(self):
        return bool(self.captures.unfinished_tasks or self.jobs.unfinished_tasks or self.groups.unfinished_tasks)

    def close(self):
        self.stop_recording()
        self.captures.join()
        self.jobs.join()
        self.halt.set()
        for thread in self.threads:
            thread.join(timeout=5)
        if any(t.is_alive() for t in self.threads):
            raise RuntimeError("设备驱动仍在结束操作，请稍后再次断开")
        for i in reversed(range(len(self.devices))):
            if i==2 and self.config.thermal=="Optris":
                continue  # released on its own IPC thread
            device=self.devices[i]
            try:
                device.disconnect()
            except Exception as exc:
                self.errors.put(f"设备释放失败：{exc}")
        self.devices.clear()


DATA_KEYS = tuple(f"{kind}_{axis}" for kind in ("velocity","displacement","frequency") for axis in "xyz") + ("temperature",)
