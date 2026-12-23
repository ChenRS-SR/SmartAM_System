"""
Camera configuration settings
"""

# 摄像头配置
CAMERA_CONFIG = {
    "main_camera_index": 0,    # 主摄像头索引（实测确认）
    "main_camera_enabled": True,  # 是否启用主摄像头
    "secondary_camera_index": 2,  # 副摄像头索引（当前实测确认）
    "secondary_camera_enabled": True,  # 是否启用副摄像头
    "fps": 30,                 # 采集帧率（2048x1536 原生档实测稳定30fps）
    # 实测结论（probe_cam_fps）：这台相机真实原生档是 2048x1536@30fps（3MP，4:3）。
    # 标称的 2592x1944（"5MP"）和 1920x1080 都是固件软缩放，实测仅 1.9fps / 3.9fps，
    # 正是之前「视频加速」「录制掉到1.8fps」的根因。故采集/录像/存图统一用 2048x1536，
    # 无需运行时切换分辨率（切换导致的卡顿也随之消除）。
    "capture_width": 2048,     # 采集分辨率宽度（相机原生3MP）
    "capture_height": 1536,    # 采集分辨率高度
    # 视频录制（三路录像功能）参数：与采集同分辨率，相机原生30fps，按20fps稳定落盘。
    "video_width": 2048,       # 视频录制宽度（原生3MP，高于1080p且不变形）
    "video_height": 1536,      # 视频录制高度
    "video_fps": 20,           # 视频录制帧率
    "video_codec": "mp4v",     # 视频编码器（实测2048x1536下编码~80fps，充足）
}

# 统一图像尺寸配置
IMAGE_CONFIG = {
    "display_width": 360,      # 优化显示宽度，节省空间
    "display_height": 220,     # 优化显示高度，节省空间
    "save_width": 2048,        # 保存宽度=原生3MP（真实分辨率，不做上采样）
    "save_height": 1536,       # 保存高度=原生3MP
    "keep_aspect_ratio": True, # 保持宽高比
    "camera_fps": 20,          # 降低相机帧率到20fps减少卡顿
    "thermal_fps": 20,          # 热像仪更新率20fps
    "ui_update_interval": 60,   # UI更新间隔60ms (20fps)
    
    # 保存时的显示控制
    "save_with_temperature": True,  # 保存时是否添加温度信息
    "save_with_colorbar": True      # 保存时是否添加色带
}

# 摄像头错误计数器
MAX_CAMERA_ERRORS = 10  # 最大连续错误次数
MAX_RECONNECT_ATTEMPTS = 3  # 最大重连尝试次数
