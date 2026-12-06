# W1700K ImmortalWrt

适用于 Quantum Fiber / Gemtek W1700K，基于 [ImmortalWrt 官方 master](https://github.com/immortalwrt/immortalwrt/tree/master)。

## 固件下载

从 [ImmortalWrt Releases](https://github.com/yahuisme/w1700k-immortalwrt/releases?q=W1700K-ImmortalWrt-) 下载。首次刷机或完整重装所用的两个镜像必须来自同一 Release。

每个 Release 提供三个镜像，按文件名后缀区分用途：

| 文件后缀 | 用途 |
| --- | --- |
| `chainload-uboot.itb` | 在原厂 U-Boot 中首次刷入或重刷 Chainloader |
| `initramfs-installer.itb` | 由 Chainloader 启动，初始化或重建 UBI2 并安装完整系统 |
| `squashfs-sysupgrade.itb` | 兼容的 UBI2 2.0 系统升级，或从 OpenWrt 不保留配置迁移 |

## 首次刷机 / 完整重装（含救砖）

首次刷机、救砖，或设备使用旧分区布局、无法确认布局时，请按 [ImmortalWrt 刷机教程](w1700k-immortalwrt-first-flash.md) 操作：先在原厂 U-Boot 中刷入 Chainloader，再启动 Installer 安装系统。

**此流程会清除原有系统与配置。无法进入原厂 U-Boot 时，本教程不适用。**

## 日常升级

已安装修正版 Chainloader、确认使用 `gemtek,w1700k-ubi` 的 UBI2 2.0 布局时，OpenWrt 和 ImmortalWrt 都可使用下列升级方式，无需重刷 Chainloader。**从 OpenWrt 迁移到 ImmortalWrt 时，不保留配置，也不要整包恢复旧配置。**

1. 备份当前配置，下载 ImmortalWrt 的 `squashfs-sysupgrade.itb`。
2. 在 **系统 → 备份 / 升级** 上传镜像。从 OpenWrt 迁移时取消勾选「保留配置」；同发行版升级也建议不保留配置。
3. 校验通过后再升级，等待设备重启，期间不要断电。SSH 可用 `sysupgrade -T -n <镜像路径>` 先测试，此命令不会刷写。**校验失败时不要强制刷写。**

## 特性

- 中文 LuCI、Aurora 主题
- 首页温度与风扇状态
- 官方 NPU/PPE 硬件加速
- 发射功率最高可配置为 30 dBm，不代表实测输出

## 预装应用

| 应用 | 功能 |
| --- | --- |
| [Airoha SoC](https://github.com/yahuisme/packages/tree/main/luci-app-airoha-npu) | SoC 与 NPU 状态 |
| [风扇控制](https://github.com/yahuisme/packages/tree/main/luci-app-airoha-fancontrol) | 温控曲线与风扇调速 |
| [FlowSense](https://github.com/yahuisme/packages/tree/main/luci-app-airoha-flowsense) | 流量与加速管理 |
| [WiFi 7](https://github.com/yahuisme/packages/tree/main/luci-app-wifi7) | 无线射频与 MLO 管理 |
| 网络唤醒 | 唤醒局域网设备 |
| 网页终端 | 在浏览器中使用终端 |

## Aurora 更新

Aurora 主题、配置应用和中文包可通过作者的签名 APK 源更新，在 **系统 → 软件包** 刷新列表即可。默认使用侧边栏和小圆角，保留配置升级时不会覆盖已有设置。

## 默认设置

首次启动或不保留配置升级后生效。

- 管理地址：`192.168.8.1`
- 登录：`root`，初始密码留空；首次登录后请设置管理员密码
- Wi-Fi 密码：`12345678`

区域为 US，2.4/5 GHz 使用 WPA2-PSK，6 GHz 使用 WPA3-SAE。

| 项目 | 2.4 GHz | 5 GHz | 6 GHz |
| --- | --- | --- | --- |
| 状态 | 开启 | 开启 | 关闭 |
| SSID | `W1700K` | `W1700K` | `W1700K-6G` |
| 信道 | 1 | 36 | 37 |
| 模式 | EHT20 | EHT160 | EHT320 |
| 配置功率 | 23 dBm | 25 dBm | 25 dBm |

## 构建与发布

每日构建 ImmortalWrt，也可手动运行 [Actions](https://github.com/yahuisme/w1700k-immortalwrt/actions/workflows/W1700K.yaml)。正式发布仅保留最新一版，不再构建或发布 OpenWrt。

[补丁说明与来源](user/w1700k-patches/SOURCES.md)
