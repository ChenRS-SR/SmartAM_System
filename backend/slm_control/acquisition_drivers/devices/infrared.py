"""
红外热像仪控制模块
Optris PI 450 / PIX Connect（Connect SDK，IPC 方式接入）

说明：
- Optris PI 450 不是 UVC 摄像头，无法用 OpenCV 直接打开。
- 本模块通过 PIX Connect（Imager.exe）的 IPC 接口读取热像数据（路线 A）。
- PIX Connect 需以 `/IPC=Temps` 参数运行（会自动尝试启动）。注意不能用
  `/Invisible` 或 `/Layout=Economy` 启动，否则相机预览无法初始化、IPC 不出帧。
- IPC 连接是线程绑定的：InitImagerIPC/RunImagerIPC 与 GetFrame2 必须在
  同一线程调用。因此本模块不在后台线程取帧，而是由上层采集线程
  通过 get_latest_frame() 在同一线程内泵送消息并取帧（与 Fotric 后台线程不同）。
- 帧数据为有符号 int16，0x8000(-32768) 为无效像素（快门闭合/超量程）。
- 温度换算取决于 GetTempRangeDecimal 返回的小数位：
    decimal >= 2 -> temp = value / 100.0          （-20..100°C 档，0.01°C 分辨率）
    decimal == 1 -> temp = (value - 1000) / 10.0  （0..250°C 档，0.1°C 分辨率）
    decimal == 0 -> temp = value - 1000           （150°C 以上档，1°C 分辨率）
"""

from ..utils.logger import driver_message
import ctypes
import os
import time
import threading
import subprocess
from datetime import datetime

import numpy as np
import cv2

from ..config.infrared_config import INFRARED_CONFIG

# IPC 事件标志（见 ImagerIPC2.h）
IPC_EVENT_INIT_COMPLETED = 0x0001
IPC_EVENT_SERVER_STOPPED = 0x0002
IPC_EVENT_CONFIG_CHANGED = 0x0004
IPC_EVENT_NEW_FRAME = 0x0008
IPC_EVENT_FRAME_INIT = 0x0010
# 注意：ImagerIPC2.h 中 0x0008 实为 FILE_CMD_READY（文件命令就绪，快照/录像完成），
# 上面 NEW_FRAME 是旧版 ImagerIPC.h 的命名，保留以兼容。这里另加正确的名字。
IPC_EVENT_FILE_CMD_READY = 0x0008

# IPC 模式（enum TIPCMode）
IPC_MODE_COLORS = 0
IPC_MODE_TEMPS = 1
IPC_MODE_ADUS = 2

# 无效像素：0x8000 作为有符号 int16
INVALID_PIXEL = -32768


class FCOORD(ctypes.Structure):
    _fields_ = [("x", ctypes.c_float), ("y", ctypes.c_float)]


class FrameMetadata2(ctypes.Structure):
    """与 ImagerIPC2.h 中 FrameMetadata2 一致的布局（#pragma pack(2)）。"""
    _pack_ = 2
    _fields_ = [
        ("Size", ctypes.c_ushort),
        ("Counter", ctypes.c_uint),
        ("CounterHW", ctypes.c_uint),
        ("Timestamp", ctypes.c_longlong),
        ("TimestampMedia", ctypes.c_longlong),
        ("FlagState", ctypes.c_int),
        ("IsSameFrame", ctypes.c_int),
        ("TempChip", ctypes.c_float),
        ("TempFlag", ctypes.c_float),
        ("TempBox", ctypes.c_float),
        ("TempOptics", ctypes.c_float),
        ("LensPosition", ctypes.c_ushort),
        ("HotSpot", FCOORD),
        ("ColdSpot", FCOORD),
        ("PIFnDI", ctypes.c_ushort),
        ("PIFDI", ctypes.c_uint),
        ("PIFnAI", ctypes.c_ushort),
        ("PIFAI", ctypes.c_ushort * 1),
    ]


class OptrisConnectSDK:
    """Optris PI 450 红外热像仪控制类（Connect SDK / PIX Connect IPC）。"""

    def __init__(self, sdk_path=None, pix_exe=None):
        self.device_connected = False
        self.last_error = "未初始化"
        self.dll = None
        self.dll_path = None
        self.sdk_path = os.path.abspath(sdk_path or INFRARED_CONFIG["sdk_path"])
        self.pix_exe = os.path.abspath(pix_exe) if pix_exe else None
        self._dll_dir_handle = None
        self.device_index = INFRARED_CONFIG["device_index"]
        self.device_model = INFRARED_CONFIG["device_model"]

        # 图像参数（连接后由 GetFrameConfig 动态更新）
        self.width = 382
        self.height = 288
        self.depth = 2
        self.frame_size = self.width * self.height
        self.metadata_size = 0

        # 帧缓冲区（复用）
        self._frame_buf = None
        self._frame_byte_size = 0
        self._decimal_mode = 2  # 温度小数位（GetTempRangeDecimal 结果）

        # IPC 线程绑定：记录建立连接的线程，仅在该线程做 DLL 调用。
        self._init_thread_id = None
        self._last_state_check = 0.0

        # 最新帧缓存（字段与 Fotric 设备保持一致，供上层通用读取）
        self.latest_frame = None
        self.frame_count = 0

        driver_message(f"ℹ️ 初始化 {INFRARED_CONFIG['device_model']} Connect SDK")
        driver_message(f"ℹ️ 分辨率: {self.width}x{self.height}")

    # ------------------------------------------------------------------ #
    # 连接流程
    # ------------------------------------------------------------------ #
    def initialize(self):
        """初始化红外热像仪（SLM 统一接口）。"""
        if not INFRARED_CONFIG["enabled"]:
            self.last_error = "红外热像仪功能已禁用"
            driver_message(f"❌ {self.last_error}")
            return False

        if not self.check_configuration():
            return False

        if not self.load_sdk():
            return False

        self.device_connected = self.connect_device()
        return self.device_connected

    def connect(self):
        """连接设备（与 initialize 等价）。"""
        return self.initialize()

    def check_configuration(self):
        """检查 SDK 路径与 DLL 是否存在。"""
        if not os.path.exists(self.sdk_path):
            self.last_error = f"SDK路径不存在: {self.sdk_path}"
            driver_message(f"❌ {self.last_error}")
            return False

        self.dll_path = os.path.join(self.sdk_path, INFRARED_CONFIG["dll_name"])
        if not os.path.exists(self.dll_path):
            self.last_error = f"DLL文件不存在: {self.dll_path}"
            driver_message(f"❌ {self.last_error}")
            return False

        driver_message(f"✅ SDK路径存在: {self.sdk_path}")
        driver_message(f"✅ DLL文件存在: {self.dll_path}")
        return True

    # ------------------------------------------------------------------ #
    # SDK 加载与函数原型
    # ------------------------------------------------------------------ #
    def load_sdk(self):
        """加载 Connect SDK DLL 并定义函数原型。"""
        # Python 3.8+ 默认不把 DLL 所在目录加入依赖搜索路径，需显式加入。
        self._dll_dir_handle = None
        if hasattr(os, "add_dll_directory"):
            self._dll_dir_handle = os.add_dll_directory(self.sdk_path)

        try:
            self.dll = ctypes.WinDLL(self.dll_path)
        except OSError as e:
            self.last_error = f"DLL加载失败: {e}"
            driver_message(f"❌ {self.last_error}")
            return False
        driver_message(f"✅ 成功加载DLL: {self.dll_path}")

        try:
            ushort = ctypes.c_ushort
            ulong = ctypes.c_ulong
            long = ctypes.c_long
            cbool = ctypes.c_bool
            cfloat = ctypes.c_float
            pint = ctypes.POINTER(ctypes.c_int)

            def bind(name, argtypes, restype):
                fn = getattr(self.dll, name)
                fn.argtypes = argtypes
                fn.restype = restype

            bind("SetImagerIPCCount", [ushort], long)
            bind("InitImagerIPC", [ushort], long)
            bind("RunImagerIPC", [ushort], long)
            bind("ReleaseImagerIPC", [ushort], long)
            bind("ImagerIPCProcessMessages", [ushort], long)
            bind("GetIPCState", [ushort, cbool], ushort)
            bind("GetFrameConfig", [ushort, pint, pint, pint], long)
            bind("GetFrameMetadataSize", [ushort, pint], long)
            bind("GetFrameQueue", [ushort], ushort)
            bind("GetFrame2", [ushort, ushort, ctypes.c_void_p, ctypes.c_uint,
                              ctypes.c_void_p, ctypes.c_uint], long)
            bind("GetIPCMode", [ushort], ushort)
            bind("SetIPCMode", [ushort, ushort], ushort)
            bind("GetTempRangeCount", [ushort], ushort)
            bind("GetTempRangeIndex", [ushort], ushort)
            bind("GetTempMinRange", [ushort, ulong], cfloat)
            bind("GetTempMaxRange", [ushort, ulong], cfloat)
            bind("GetTempRangeDecimal", [ushort, cbool], ushort)
            bind("GetTempTarget", [ushort], cfloat)
            bind("GetTempChip", [ushort], cfloat)
            bind("GetTempFlag", [ushort], cfloat)
            bind("GetTempBox", [ushort], cfloat)
            bind("GetTempOptics", [ushort], cfloat)
            bind("GetSerialNumber", [ushort], ulong)
            bind("GetFlag", [ushort], cbool)
            bind("SetFlag", [ushort, cbool], cbool)
            bind("RenewFlag", [ushort], cbool)

            # 文件命令（PIX Connect 直接录制/快照，见 ImagerIPC2.h）
            bind("FileRecord", [ushort], None)                                  # void FileRecord(WORD index) 开始录制
            bind("FileStop", [ushort], None)                                    # void FileStop(WORD index)   停止录制
            bind("FileSnapshot", [ushort], None)                                # void FileSnapshot(WORD index) 单帧快照
            bind("FilePlay", [ushort], None)
            bind("FilePause", [ushort], None)
            bind("FileOpen", [ushort, ctypes.c_wchar_p], ushort)                # USHORT FileOpen(WORD index, wchar_t* FileName)
            bind("GetPathOfStoredFile", [ushort, ctypes.c_wchar_p, ctypes.c_int], long)  # HRESULT GetPathOfStoredFile(WORD, wchar_t*, int)

            driver_message("✅ Connect SDK函数原型定义成功")
            return True
        except Exception as e:
            self.last_error = f"Connect SDK函数定义失败: {e}"
            driver_message(f"❌ {self.last_error}")
            return False

    # ------------------------------------------------------------------ #
    # IPC 连接
    # ------------------------------------------------------------------ #
    def connect_device(self):
        """建立 IPC 连接（本方法必须与后续取帧在同一线程）。"""
        if not self.dll:
            self.last_error = "SDK未加载"
            driver_message(f"❌ {self.last_error}")
            return False

        if self.dll.SetImagerIPCCount(1) != 0:
            self.last_error = "设置 IPC 实例数量失败"
            driver_message(f"❌ {self.last_error}")
            return False

        # PIX Connect 必须先运行且开启 IPC 服务；未运行时自动启动。
        self._ensure_pix_connect_running()

        # Init 需要重试：PIX Connect 启动后需时间建立 IPC 服务。
        result = -1
        driver_message(f"ℹ️ 正在初始化IPC连接，设备索引: {self.device_index}")
        for attempt in range(12):
            result = self.dll.InitImagerIPC(self.device_index)
            if result == 0:
                break
            time.sleep(2.5)

        if result != 0:
            error_code = ctypes.c_ulong(result).value
            self.last_error = f"IPC初始化失败，错误代码: 0x{error_code:08X}"
            driver_message(f"❌ {self.last_error}")
            driver_message("⚠️ 请确认 PIX Connect 已启动且设备已连接")
            return False

        if self.dll.RunImagerIPC(self.device_index) != 0:
            self.last_error = "启动IPC失败"
            driver_message(f"❌ {self.last_error}")
            return False

        # 等待初始化完成 + 帧配置就绪。
        if not self._wait_ready():
            self.dll.ReleaseImagerIPC(self.device_index)
            return False

        # 读取实际图像配置。
        self._read_frame_config()

        # 切换到温度模式（ipcTemps），保证拿到温度数据而非伪彩色 YCbCr。
        self._ensure_temps_mode()

        # 读取温度小数位，决定换算公式。
        self._decimal_mode = int(self.dll.GetTempRangeDecimal(self.device_index, True))

        self.last_error = ""
        self.device_connected = True
        # 记录建立连接的线程：IPC 线程绑定，后续取帧只能在该线程进行。
        self._init_thread_id = threading.get_ident()
        driver_message("✅ Connect SDK连接成功")
        driver_message(f"ℹ️ 实际图像配置: {self.width}x{self.height} depth={self.depth}")
        driver_message(f"ℹ️ IPC模式: Temps(温度)  温度小数位: {self._decimal_mode}")
        return True

    def _wait_ready(self):
        """等待 IPC InitCompleted 与 FrameInit 事件。"""
        deadline = time.time() + 60.0
        got_frame_init = False
        got_init_completed = False

        while time.time() < deadline:
            state = self.dll.GetIPCState(self.device_index, True)
            # 泵送 IPC 消息队列：驱动 InitCompleted/FrameInit/NewFrame 等事件到达。
            self.dll.ImagerIPCProcessMessages(self.device_index)
            if state & IPC_EVENT_SERVER_STOPPED:
                self.last_error = "PIX Connect IPC 服务器已停止"
                driver_message(f"❌ {self.last_error}")
                return False
            if state & IPC_EVENT_FRAME_INIT:
                got_frame_init = True
            if state & IPC_EVENT_INIT_COMPLETED:
                got_init_completed = True
            if got_init_completed and got_frame_init:
                return True
            time.sleep(0.1)

        self.last_error = "等待 PIX Connect IPC 就绪超时"
        driver_message(f"❌ {self.last_error}")
        return False

    def _read_frame_config(self):
        """读取帧宽高、深度与元数据大小。"""
        w = ctypes.c_int()
        h = ctypes.c_int()
        d = ctypes.c_int()
        if self.dll.GetFrameConfig(self.device_index, ctypes.byref(w), ctypes.byref(h), ctypes.byref(d)) == 0:
            self.width = w.value
            self.height = h.value
            self.depth = d.value
            self.frame_size = self.width * self.height

        ms = ctypes.c_int()
        if self.dll.GetFrameMetadataSize(self.device_index, ctypes.byref(ms)) == 0:
            self.metadata_size = ms.value
        else:
            self.metadata_size = ctypes.sizeof(FrameMetadata2)

        self._frame_byte_size = self.frame_size * self.depth
        self._frame_buf = (ctypes.c_ubyte * self._frame_byte_size)()

    def _ensure_temps_mode(self):
        """确保 IPC 处于温度模式（否则返回的是伪彩色 YCbCr 数据）。"""
        if self.dll.GetIPCMode(self.device_index) != IPC_MODE_TEMPS:
            driver_message("ℹ️ 切换 IPC 模式到 Temps(温度) ...")
            self.dll.SetIPCMode(self.device_index, IPC_MODE_TEMPS)
            time.sleep(0.5)

    # ------------------------------------------------------------------ #
    # PIX Connect 自动启动
    # ------------------------------------------------------------------ #
    def _ensure_pix_connect_running(self):
        """确保 PIX Connect 进程存在；已运行时不重复启动。

        注意：必须用正常窗口启动（不能带 /Invisible 或 /Layout=Economy），
        否则 PIX Connect 无法初始化相机预览（报「无法运行预览图」），IPC 不出帧。
        """
        if self._pix_connect_running():
            driver_message("ℹ️ PIX Connect 已在运行")
            return

        exe = self.pix_exe or os.path.abspath(
            os.path.join(self.sdk_path, "..", "..", "..", "..", "Imager.exe")
        )

        if not os.path.exists(exe):
            driver_message(f"⚠️ 未找到 PIX Connect 可执行文件: {exe}")
            return

        try:
            subprocess.Popen(
                [exe, "/Nosplash", "/IPC=Temps"],
                cwd=os.path.dirname(exe),
            )
            driver_message(f"ℹ️ 已自动启动 PIX Connect (正常窗口, /IPC=Temps): {exe}")
        except Exception as exc:
            driver_message(f"⚠️ 自动启动 PIX Connect 失败: {exc}")

    def _pix_connect_running(self):
        try:
            r = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Imager.exe"],
                # tasklist 的本地化输出使用 Windows 代码页。直接按字节
                # 匹配英文进程名，避免 PYTHONUTF8=1 时解码失败而误判为未运行。
                capture_output=True, text=False, timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return b"Imager.exe" in (r.stdout or b"")
        except Exception:
            return False

    # ------------------------------------------------------------------ #
    # 帧采集（必须在初始化所在线程调用）
    # ------------------------------------------------------------------ #
    def _poll_frame(self):
        """泵送 IPC 消息并取出最新帧。

        IPC 连接线程绑定，只有初始化所在线程可调用 DLL；其他线程直接返回，
        仅读取缓存的 latest_frame。
        """
        if not self.dll or not self.device_connected:
            return
        if threading.get_ident() != self._init_thread_id:
            return

        try:
            self.dll.ImagerIPCProcessMessages(self.device_index)

            now = time.time()
            if now - self._last_state_check > 0.5:
                self._last_state_check = now
                state = self.dll.GetIPCState(self.device_index, True)
                if state & IPC_EVENT_SERVER_STOPPED:
                    self.device_connected = False
                    self.last_error = "PIX Connect IPC 服务器已停止"
                    driver_message(f"⚠️ {self.last_error}")
                    return
                if state & IPC_EVENT_FRAME_INIT:
                    self._read_frame_config()

            # 排空帧队列，只保留最新一帧，避免队列堆积。
            while self.dll.GetFrameQueue(self.device_index) > 0:
                self._grab_frame()
        except Exception as e:
            if not hasattr(self, "_last_poll_error") or time.time() - self._last_poll_error > 2.0:
                driver_message(f"⚠️ 帧采集异常: {e}")
                self._last_poll_error = time.time()

    def _grab_frame(self):
        """读取一帧并转换为温度矩阵。"""
        meta = FrameMetadata2()
        ret = self.dll.GetFrame2(
            self.device_index, 0,
            ctypes.cast(self._frame_buf, ctypes.c_void_p), self._frame_byte_size,
            ctypes.byref(meta), ctypes.sizeof(meta),
        )
        if ret != 0:
            return

        raw = np.frombuffer(self._frame_buf, dtype=np.int16, count=self.frame_size)
        raw = raw.reshape((self.height, self.width)).astype(np.float32)

        valid_mask = raw != INVALID_PIXEL
        if not valid_mask.any():
            # 快门刚打开/预热阶段，整帧无效，保留上一帧。
            return

        temp = self._raw_to_temperature(raw, valid_mask)
        temp_min = float(np.min(temp[valid_mask]))
        temp_max = float(np.max(temp[valid_mask]))
        temp_avg = float(np.mean(temp[valid_mask]))

        # 用有效像素中位数填充无效点，保证显示与统计不出现 NaN。
        median = float(np.median(temp[valid_mask]))
        temp[~valid_mask] = median

        self.frame_count += 1
        self.latest_frame = {
            "frame": temp.astype(np.float32),
            "temp_min": temp_min,
            "temp_max": temp_max,
            "temp_avg": temp_avg,
            "frame_id": self.frame_count,
            "timestamp": datetime.now(),
        }

    def _raw_to_temperature(self, raw, valid_mask):
        """把有符号 int16 原始值换算为摄氏温度，无效像素置 NaN。"""
        if self._decimal_mode >= 2:
            temp = raw / 100.0
        elif self._decimal_mode == 1:
            temp = (raw - 1000.0) / 10.0
        else:
            temp = raw - 1000.0
        temp[~valid_mask] = np.nan
        return temp

    # ------------------------------------------------------------------ #
    # SLM 统一接口
    # ------------------------------------------------------------------ #
    @property
    def is_connected(self):
        return self.device_connected

    def get_thermal_data(self):
        """获取最新温度矩阵（float32，°C），无数据返回 None。"""
        self._poll_frame()
        if self.latest_frame is None:
            return None
        return self.latest_frame["frame"]

    def _colorize(self, frame, temp_min, temp_max):
        """把温度矩阵上色为伪彩色 BGR（JET + save_scale_factor 放大）。"""
        if temp_max > temp_min:
            normalized = ((frame - temp_min) / (temp_max - temp_min) * 255).astype(np.uint8)
        else:
            normalized = np.zeros_like(frame, dtype=np.uint8)
        colored = cv2.applyColorMap(normalized, cv2.COLORMAP_JET)
        save_scale = int(INFRARED_CONFIG.get("save_scale_factor", 3))
        if save_scale > 1:
            colored = cv2.resize(
                colored,
                (self.width * save_scale, self.height * save_scale),
                interpolation=cv2.INTER_CUBIC,
            )
        return colored

    def get_colored_frame(self):
        """返回当前热像的伪彩色 BGR 帧（JET + 放大），无数据返回 None。"""
        self._poll_frame()
        if self.latest_frame is None:
            return None
        f = self.latest_frame
        return self._colorize(f["frame"], f["temp_min"], f["temp_max"])

    def get_colored_frame_if_new(self, last_frame_id):
        """轮询最新帧，仅当帧号变化时才重新上色，返回 (colored, frame_id)。

        用于录像循环：避免对同一帧反复上色，降低主线程开销。
        无新帧/无数据时返回 (None, last_frame_id)，由调用方决定是否重复上一帧。
        """
        self._poll_frame()
        if self.latest_frame is None:
            return None, last_frame_id
        fid = self.latest_frame["frame_id"]
        if fid == last_frame_id:
            return None, last_frame_id
        f = self.latest_frame
        return self._colorize(f["frame"], f["temp_min"], f["temp_max"]), fid

    def get_latest_frame(self):
        """获取最新帧完整信息（dict，含 frame/temp_min/temp_max/temp_avg 等）。"""
        self._poll_frame()
        return self.latest_frame

    def get_temperature_stats(self):
        """获取温度统计信息。"""
        self._poll_frame()
        if self.latest_frame is None:
            return None
        f = self.latest_frame
        return {
            "min_temp": f["temp_min"],
            "max_temp": f["temp_max"],
            "avg_temp": f["temp_avg"],
            "frame_id": f["frame_id"],
            "timestamp": f["timestamp"],
        }

    def get_current_temp_range(self):
        """获取当前帧温度最值 (min, max)，无数据返回 (None, None)。"""
        self._poll_frame()
        if self.latest_frame is None:
            return None, None
        return self.latest_frame["temp_min"], self.latest_frame["temp_max"]

    def get_point_temperature(self, x, y, use_cache=True):
        """获取指定像素 (x, y) 的温度，越界返回 None。"""
        self._poll_frame()
        if self.latest_frame is None:
            return None
        frame = self.latest_frame["frame"]
        if x < 0 or y < 0 or x >= self.width or y >= self.height:
            return None
        return float(frame[y, x])

    def check_status(self):
        """检查设备是否正常工作。"""
        self._poll_frame()
        return self.device_connected and self.latest_frame is not None

    # ------------------------------------------------------------------ #
    # 保存
    # ------------------------------------------------------------------ #
    def save_current_frame(self, filepath):
        """保存热像 PNG（到 CH3）与温度 NPZ（到同级 CH3_Data）。"""
        if self.latest_frame is None:
            return False

        frame = self.latest_frame["frame"]
        temp_min = self.latest_frame["temp_min"]
        temp_max = self.latest_frame["temp_max"]

        base_dir = os.path.dirname(filepath)
        filename = os.path.basename(filepath)

        # CH3 图片保存在 images/CH3，温度矩阵统一保存到同级 CH3_Data。
        images_dir = os.path.dirname(base_dir)
        data_dir = os.path.join(images_dir, "CH3_Data")
        os.makedirs(data_dir, exist_ok=True)

        # 1. 保存压缩 NPZ 到 CH3_Data。
        try:
            metadata = {
                "timestamp": self.latest_frame["timestamp"].isoformat(),
                "frame_id": self.latest_frame["frame_id"],
                "temp_min": temp_min,
                "temp_max": temp_max,
                "temp_avg": self.latest_frame["temp_avg"],
                "width": self.width,
                "height": self.height,
            }
            np.savez_compressed(
                os.path.join(data_dir, filename + ".npz"),
                thermal_data=frame,
                data_type="thermal_snapshot",
                metadata=metadata,
            )
        except Exception as e:
            driver_message(f"⚠️ 保存温度数据失败: {e}")

        # 2. 保存伪彩色 PNG 到 CH3。
        try:
            colored = self._colorize(frame, temp_min, temp_max)

            png_path = f"{filepath}.png"
            success = cv2.imwrite(png_path, colored)
            if not success:
                # 中文路径兼容保存。
                result, encimg = cv2.imencode(".png", colored)
                if result:
                    encimg.tofile(png_path)
                    success = True
            return bool(success)
        except Exception as e:
            driver_message(f"⚠️ 保存热像图失败: {e}")
            return False

    def save_frame_with_panel_settings(self, filepath, thermal_panel=None):
        """使用面板设置保存（Optris 无需额外插值，直接复用基础保存）。"""
        return self.save_current_frame(filepath)

    # ------------------------------------------------------------------ #
    # PIX Connect 直接录制（三路视频录像的 CH3 路）
    # ------------------------------------------------------------------ #
    def start_recording(self):
        """让 PIX Connect 开始录制（等同点击录制按钮），录辐射视频 .ravi。

        注意：FileRecord 与 IPC 连接线程绑定，必须在初始化线程（主 GUI 线程）
        调用，因此按钮回调里直接调用即可。
        """
        if not self.dll or not self.device_connected:
            return False
        if threading.get_ident() != self._init_thread_id:
            return False
        try:
            self.dll.FileRecord(self.device_index)
            return True
        except Exception as e:
            driver_message(f"⚠️ 启动 PIX Connect 录制失败: {e}")
            return False

    def stop_recording(self):
        """让 PIX Connect 停止录制，返回刚保存的文件路径（失败返回 None）。"""
        if not self.dll or not self.device_connected:
            return None
        if threading.get_ident() != self._init_thread_id:
            return None
        try:
            self.dll.FileStop(self.device_index)
        except Exception as e:
            driver_message(f"⚠️ 停止 PIX Connect 录制失败: {e}")
            return None
        # 文件最终化可能稍慢，轮询等待路径就绪（IPC_EVENT_FILE_CMD_READY 之后）
        for _ in range(10):
            path = self.get_stored_file_path()
            if path:
                return path
            time.sleep(0.5)
        return self.get_stored_file_path()

    def get_stored_file_path(self):
        """返回 PIX Connect 最近保存（快照/录像）的文件路径，失败返回 None。"""
        if not self.dll or not self.device_connected:
            return None
        if threading.get_ident() != self._init_thread_id:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            if self.dll.GetPathOfStoredFile(self.device_index, buf, 1024) == 0:
                return buf.value
        except Exception as e:
            driver_message(f"⚠️ 获取 PIX Connect 文件路径失败: {e}")
        return None

    # ------------------------------------------------------------------ #
    # 清理
    # ------------------------------------------------------------------ #
    def stop_monitoring(self):
        """停止采集（Optris 无后台线程，此方法为空操作，仅用于接口兼容）。"""
        pass

    def disconnect(self):
        """断开连接并释放资源。"""
        if self.dll and self.device_connected:
            try:
                self.dll.ReleaseImagerIPC(self.device_index)
            except Exception:
                pass
        self.device_connected = False
        self.latest_frame = None
        if self._dll_dir_handle is not None:
            self._dll_dir_handle.close()
            self._dll_dir_handle = None

    def __del__(self):
        try:
            self.disconnect()
        except Exception:
            pass
