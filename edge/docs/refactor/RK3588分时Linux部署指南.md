# RK3588 分时 Linux 部署指南（1920×1080 口径）

> 基准：开发包 `New-SmartCabinet`（2026-12-28 Linux 分时版）。部署时整体拷贝到板子，本包为准。
> 分辨率口径：**1920×1080 / MJPG**（与开发包 config.ini 一致，不用 720p）。

## 1. 交付物清单（从开发包拷贝）

| 路径 | 说明 |
| --- | --- |
| `edge/` 整目录 | 生产代码（含 Linux 分时版 `v4l2_timeshare_server.py` / `v4l2_timeshare_backend.py`） |
| `edge/config/config.ini` | 已含 1080p 逐路分辨率与 `timeshare_mode = 1` |
| `edge/config/color_band_roi.xml` 等 | ROI/色表/映射三表（1080p 基准，勿用部署包里的 720p 旧表覆盖） |
| `edge/lab/v4l2_timeshare_selfcheck.py` | 上板自检脚本 |

**不需要**：`tools/dshow_enum/`、`ds_timeshare_server.exe`（Windows 专用，Linux 不加载）。

## 2. 依赖安装（两种方式，优先在线）

生产运行只需 `numpy` + `opencv-python`（色环模式不走 YOLO/onnx）。

**方式 A（推荐，板端能上网时）**：板端直接在线装，无需关心 wheel 的 ABI：

```bash
./venv/bin/pip install numpy opencv-python
```

**方式 B（离线 wheel，板端无网络时）**：Windows 侧下载 aarch64 wheel，注意**盘符用 `E:\tempFile`（本机无 F 盘）**，且 `--python-version` 必须匹配板子 `python3 --version`（3.11 填 311/cp311，3.9 填 39/cp39）：

```bat
D:\anaconda3\python.exe -m pip download numpy opencv-python --only-binary=:all: --platform manylinux2014_aarch64 --python-version 3.11 --implementation cp --abi cp311 -d E:\tempFile\rk3588_wheels
```

> 已为 Python 3.11 下载好两份 wheel 在 `E:\tempFile\rk3588_wheels`（numpy-2.2.6-cp311、opencv_python-5.1.0.95-cp37-abi3 通用）；若板子是 3.9/3.10，需按上面命令重下对应 cp39/cp310 的 numpy。

## 3. 网线直连 + 无线共享上网（ICS，推荐）

前提：**先把 USB 有线网卡插上并确认驱动就绪**（设备管理器里不是黄色感叹号，`Get-NetAdapter` 能看到物理网卡）。

**Windows 侧开启 ICS（无线共享给有线）**：
1. 右键开始 → 运行 → `ncpa.cpl` 打开"网络连接"；
2. 右键 **WLAN**（正在上网的无线网卡）→ 属性 → **共享** 选项卡；
3. 勾选「允许其他网络用户通过此计算机的 Internet 连接来连接」，"家庭网络连接"选 **直连 3588 的那块 USB 有线网卡** → 确定；
4. Windows 会自动把该有线网卡设为 **192.168.137.1/24** 并启用 DHCP 服务（不用再手动配静态 IP）。

**3588 端改为 DHCP 自动获取**（接一次键盘显示器或串口配一次）：

```bash
sudo nmcli con mod "Wired connection 1" ipv4.method auto
sudo nmcli con up "Wired connection 1"
```

验证：板端 `ip addr` 应拿到 `192.168.137.x`，`ping 192.168.137.1` 通、`ping 8.8.8.8` 通，即可直接在线装依赖 + scp。

**不用共享、纯直连（备选）**：Windows 有线网卡设 `192.168.2.1/24`，3588 设 `192.168.2.2/24`（`nmcli ... ipv4.method manual ipv4.addresses 192.168.2.2/24`），但板端无法上网。

## 4. 传文件与安装（Windows → 3588）

```bat
scp -r D:\CFDZ\BYJSJ\New-SmartCabinet\edge root@192.168.137.xxx:/root/edge
scp -r E:\tempFile\rk3588_wheels root@192.168.137.xxx:/root/wheels
```

> `192.168.137.xxx` 换成板端 `ip addr` 实际拿到的地址；纯直连模式则是 `192.168.2.2`。

3588 端建 venv 并装依赖：

```bash
cd /root
python3 -m venv venv
./venv/bin/pip install --no-index --find-links /root/wheels numpy opencv-python
usermod -aG video root   # 摄像头设备权限（重登录生效）
```

## 5. 上板自检（先跑这个，别直接上生产）

```bash
cd /root
./venv/bin/python edge/lab/v4l2_timeshare_selfcheck.py 5
```

输出三段：可出图设备列表 → **1080p 并行开流测试**（决定方案二可行性）→ 分时串行取帧速率（p50/max 每路）。
把这三段输出发回来，我据此定 3588 上的最终速率口径与方案二改造。

## 6. 生产启动

```bash
cd /root
# 上位机侧先起模拟器/驱动（监听9000），然后：
./venv/bin/python -m edge.main
```

首次上板建议把 `config.ini` 里 `camera_identity_1/2` 先注释掉（走插入顺序绑定），稳定后再按 `/dev/v4l/by-id/` 路径绑死。

## 7. 常见问题

| 现象 | 处置 |
| --- | --- |
| `BUILD_FAIL 1` | `/dev/video1` 打不开：查 `ls /dev/video*`、权限、是否被别的进程占用（fuser /dev/video1） |
| 每路相机多个 /dev/videoN 节点 | UVC 正常现象（视频+元数据节点）；节点序号以自检脚本"可出图"结果为准 |
| 画面发黄/偏色 | 上一次白平衡实验残留（Windows 口径的教训在 Linux 同样适用）：重插拔相机复位 |
| 取帧周期 >1s/路 | 把自检输出发我，评估升级常驻 fd + STREAMON/OFF 的 C 版 |
