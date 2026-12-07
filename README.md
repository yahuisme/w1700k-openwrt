# W1700K ImmortalWrt

适用于 Quantum Fiber / Gemtek W1700K，基于 [ImmortalWrt 官方 master](https://github.com/immortalwrt/immortalwrt/tree/master)。

## 固件下载

[下载固件](https://github.com/yahuisme/w1700k-immortalwrt/releases?q=W1700K-ImmortalWrt-) · [首次刷机、重装与救砖](w1700k-immortalwrt-first-flash.md) · [升级与迁移](w1700k-immortalwrt-first-flash.md#升级与迁移)

| 文件后缀 | 用途 |
| --- | --- |
| `chainload-uboot.itb` | 在原厂 U-Boot 中首次刷入或重刷 Chainloader |
| `initramfs-installer.itb` | 由 Chainloader 启动，初始化或重建 UBI2 并安装完整系统 |
| `squashfs-sysupgrade.itb` | 已安装修正版 Chainloader 的兼容 UBI2 2.0 系统升级或迁移 |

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

Aurora 主题、配置应用和中文包可通过作者的签名 APK 源更新。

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

每日构建 ImmortalWrt，也可手动运行 [Actions](https://github.com/yahuisme/w1700k-immortalwrt/actions/workflows/W1700K.yaml)。仅保留最新一版。

[补丁说明与来源](user/w1700k-patches/SOURCES.md)
