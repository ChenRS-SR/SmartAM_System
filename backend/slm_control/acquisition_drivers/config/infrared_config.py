"""
Infrared camera configuration settings
"""

from pathlib import Path
import os


def default_sdk_dir():
    """Find an installed PIX Connect SDK; callers may override this path."""
    override = os.environ.get("SMARTAM_OPTRIS_SDK_DIR")
    if override:
        return override
    suffix = Path("SDK/Connect SDK/Lib/v120")
    roots = [
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Optris/PIX Connect",
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Optris/PIX Connect",
        Path("D:/optics/PIX Connect"),
    ]
    for root in roots:
        directory = root / suffix
        if (directory / "ImagerIPC2x64.dll").is_file():
            return str(directory)
    return str(roots[0] / suffix)


# 红外热像仪配置 (Optris PI450i LT Connect SDK)
# 基于成功的测试程序配置
INFRARED_CONFIG = {
    "device_model": "PI450i LT",        # 设备型号 (已验证: PI400/450 #19012006)
    "sdk_type": "Connect SDK",          # 使用Connect SDK（已验证成功）
    "sdk_path": default_sdk_dir(),
    "dll_arch": "x64",                  # DLL架构 (x64/Win32)
    "dll_name": "ImagerIPC2x64.dll",    # Connect SDK DLL名称
    "enabled": True,                    # 启用 Optris 红外热像仪
    "fov": "18°x14°",                  # 视场角
    "temperature_range": (-20, 100),   # 温度测量范围 (°C) - 根据实际测试调整
    "emissivity": 1.0,                 # 发射率设置 (根据PIX Connect界面)
    "framerate": 25.0,                 # 帧率 (调整到25 FPS，避免连接不稳定)
    "device_index": 0,                 # IPC设备索引
    "data_mode": "Temps",              # 数据模式: 温度值（已在PIX Connect中设置）
    "temperature_offset": 0.0,         # 全局温度补偿偏移量 (°C) - 用于矫正热场绝对温度
    "gui_update_rate": 50,             # GUI更新率 (ms) - 调整到50ms，提高稳定性
    "data_timeout": 100,               # 数据获取超时 (ms) - 恢复到100ms，确保连接稳定
    "fast_mode": False,                # 禁用快速模式，确保稳定性
    "skip_frames": 1,                  # 适度跳帧 (跳1帧)，平衡性能和稳定性
    "save_scale_factor": 3,            # 保存PNG时的放大倍数（原生382x288偏小，插值放大更清晰；1=原始尺寸）
    # 温度梯度补偿配置 (针对倾斜安装角度)
    "gradient_compensation": {
        "enabled": False,              # 默认关闭梯度补偿
        "vertical_gradient": -0.15,    # 垂直温度梯度 (°C/像素) - 负值表示上热下冷
        "horizontal_gradient": 0.0,    # 水平温度梯度 (°C/像素)
        "reference_point": "center",   # 参考点位置 ("center", "top", "bottom")
        "compensation_strength": 1.0,  # 补偿强度 (0.0-2.0, 1.0为完全补偿)
        "auto_calibration": {
            "enabled": False,          # 禁用自动校准 - 改为纯手动调整
            "sample_frames": 10,       # 校准用的采样帧数
            "min_temp_range": 2.0,     # 最小温度范围要求 (°C)
            "edge_exclusion": 0.1      # 边缘排除比例 (避免边缘效应)
        }
    }
}
