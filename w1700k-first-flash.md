# W1700K ImmortalWrt 首次刷机 / 完整重装（含救砖）

本教程适用于首次刷机、救砖重装，以及旧分区布局或布局不明的设备。先在原厂 U-Boot 中刷入 Chainloader，再启动 Installer 安装系统。无法进入原厂 U-Boot 时，本教程不适用。

> 仅适用于 Quantum Fiber / Gemtek W1700K。首次刷机和完整重装都会清除原有系统与配置。刷写前确认型号，将本机原厂数据备份到电脑；刷写期间不要断电。

已安装修正版 Chainloader，且确认设备标识为 `gemtek,w1700k-ubi`、UBI2 兼容版本为 2.0 的设备，请直接查看[升级与迁移](#升级与迁移)，无需重刷 Chainloader。

## 1. 准备

- 刷写前确认设备符合 [Installer 硬件要求](installer/README.md#硬件要求)
- Windows 电脑、网线、3.3V USB-TTL
- [PuTTY 中文版](https://github.com/larryli/putty)：串口终端
- [Tftpd64 官方下载](https://github.com/PJO2/tftpd64/releases/)：TFTP 服务

从 [ImmortalWrt Releases](https://github.com/yahuisme/w1700k-immortalwrt/releases?q=W1700K-ImmortalWrt-) 下载同一次发布的两个文件。`C:\tftp` 只放这次下载的两个文件：

```text
immortalwrt-airoha-an7581-gemtek_w1700k-ubi-chainload-uboot.itb
immortalwrt-airoha-an7581-gemtek_w1700k-ubi-initramfs-installer.itb
```

## 2. 连接与设置

### 接线

路由器保持断电。网口朝向自己时，UART 从左到右：

```text
1    2     3     4     5
TX   GND   VCC   N/A   RX
```

USB-TTL 只接以下三根线：

```text
W1700K TX  → TTL RX
W1700K GND → TTL GND
W1700K RX  → TTL TX
```

**不接 VCC。必须使用 3.3V TTL，不能使用 RS-232。**

电脑用网线直连 W1700K **黄色 1G LAN 口**。

### PuTTY

COM 端口见 Windows「设备管理器 → 端口」。

```text
连接类型：串口（Serial）
串口：实际 COM 号，例如 COM3
速度：115200
数据位：8
停止位：1
校验：无（None）
流控：无（None）
```

打开串口，路由器暂不通电。

### 电脑有线网卡

```text
IP 地址：  192.168.1.10
子网掩码： 255.255.255.0
网关：     留空
DNS：      留空
```

暂时关闭 Wi-Fi、VPN 和其他虚拟网卡。

### Tftpd64

- `Current Directory`：`C:\tftp`
- `Server interfaces`：`192.168.1.10`
- 防火墙提示：允许 Tftpd64 通过专用网络

## 3. 刷入系统

### 写入 Chainloader

**以下命令只在原厂 U-Boot 中执行，不能在替换版 U-Boot 中执行。认不出原厂提示符就停止。**

先核对下载的文件，将 `C:\tftp` 中本次发布的 Chainloader 改名为 `tclinux.bin`，Installer 文件名不变。不要用旧的 `tclinux.bin`。原厂 U-Boot 可能截断长命令，以下命令不要合成一行。

通电，看到第一处 `Hit any key to stop autoboot` 时按 Enter 或空格。停在原厂 U-Boot 后快速逐行设置 TFTP 地址（仅临时生效，不执行 `saveenv`）：

```text
setenv serverip 192.168.1.10
setenv ipaddr 192.168.1.1
```

立即用短命令开始传输：

```text
tftpboot 0x89000000 tclinux.bin
```

继续前确认：

- Tftpd64 请求的是 `tclinux.bin`，串口显示文件完整加载到 `0x89000000`。
- 文件大小不超过 `0x100000` 字节。

**下载失败时不要擦写。** 下载成功后，用 `printenv bootcmd bootcmd_orig` 查看并保存启动参数。已有 `bootcmd_orig` 就保留原值；只有确认 `bootcmd` 仍是原厂值且没有备份时，才用 `setenv bootcmd_orig "$bootcmd"` 备份。

无论以前是否刷过，均逐行执行。**每步确认成功后再继续；如有报错，停在原厂 U-Boot，不要重启，保留串口日志。**

用 `printenv bootcmd` 核对实际值应为 `bootcmd=flash read 0x600000 0x100000 $loadaddr; bootm`（`$loadaddr` 应原样显示）。有截断、缺项或多余引号时不要擦写。

确认 Chainloader 写入成功后才执行 `saveenv`，避免过早保存指向未写好镜像的启动命令。确认 `saveenv` 成功、Tftpd64 正在运行且目录中有 Installer，再重启。

```text
setenv one flash read 0x600000 0x100000 \$loadaddr
setenv two "; bootm"
setenv bootcmd "$one$two"
printenv bootcmd
flash erase 0x600000 0x100000
flash write 0x600000 0x100000 0x89000000
saveenv
reset
```

### 启动 Installer

Chainloader 写入成功后，从 TFTP 目录移除临时的 `tclinux.bin`，避免它被误当成 Installer 提供给设备。

Chainloader 菜单出现后，默认只有约 3 秒；立即用方向键选中下列项目，再按 Enter：

```text
Boot installer via TFTP.
```

错过倒计时可能会启动原有系统。重启进入 Chainloader 菜单即可，无需重刷。

在 Tftpd64 核对请求名，默认是 `immortalwrt-airoha-an7581-gemtek_w1700k-ubi-initramfs-installer.itb`。如仍请求旧名称，把本次下载的 Installer 复制一份并改成请求名，再选一次菜单；不要使用之前下载的文件。

确认加载的是本次下载的 Installer，再在串口处理以下提示：

```text
Initialize/reinstall UBI2 on mtd2 and erase its contents? (yes/no)
```

- 输入 `yes` 并按 Enter：开始安装。
- 输入 `no`：取消。

等待以下提示，并让设备自动重启：

```text
[installer] Install complete. Rebooting...
```

> 进入命令行不代表安装完成，短暂无输出时不要断电。报错或未自动重启时，保留完整串口日志，不要盲目重刷。

## 4. 登录后台

安装完成后无需再刷升级镜像。

1. 电脑保持连接黄色 1G LAN 口。
2. 将有线网卡恢复为自动获取 IP 和 DNS。
3. 等待重新获取地址，打开 `192.168.8.1`。

- 用户名：`root`
- 初始密码：留空

登录后先设置管理员密码，再配置上网和无线。

`192.168.1.1` 用于 U-Boot 下载；正式系统默认地址为 `192.168.8.1`。

## 升级与迁移

只有已安装修正版 Chainloader、设备标识为 `gemtek,w1700k-ubi` 且 UBI2 兼容版本为 2.0 的设备，才能用 `squashfs-sysupgrade.itb` 升级 ImmortalWrt 或从 OpenWrt 迁移。旧布局或布局不明时，走上面的完整重装流程。

1. 备份当前配置，从上面的 Releases 链接下载 `immortalwrt-airoha-an7581-gemtek_w1700k-ubi-squashfs-sysupgrade.itb`。
2. 在 **系统 → 备份 / 升级** 上传镜像。从 OpenWrt 迁移时不保留配置，也不要整包恢复旧配置；同发行版升级也建议不保留配置。
3. 镜像校验通过后再升级，等待重启，期间不要断电。SSH 可先运行 `sysupgrade -T -n <镜像路径>`，仅校验，不刷写。**校验失败时不要强制刷写。**

## 遇到问题

**串口无输出**

检查 COM 端口、`115200` 速率、流控 `None`，以及 TX/RX 交叉连接和 GND。

**TFTP 失败**

检查电脑 IP、Tftpd64 网卡、目录、请求文件名和防火墙。若原厂 U-Boot 一直显示 `T T T` 或错过短暂的传输窗口，不要擦写；断电重启，再次中断原厂启动，重设两个临时 IP 并立即执行短 `tftpboot` 命令。

**后台打不开**

- 确认安装完成且已重启，电脑已恢复自动获取地址。
- 用 `ipconfig` 查看直连网卡通过 DHCP 获得的 IPv4 默认网关，先试该地址。默认设置未生效时，LAN 可能仍用 `192.168.1.1`。
- 没拿到地址就重插网线；仍不通时，查看 TTL 串口启动日志，确认已进入正式系统而非 Installer 或 Recovery。可在正式系统串口运行 `ip -4 addr show br-lan` 查看 LAN 地址。不要仅因网页打不开就重刷。

**提示原厂数据损坏**

使用本设备原有备份恢复，不要使用其他设备的数据。

[返回项目首页](README.md) · [OpenWrt 设备资料](https://openwrt.org/toh/gemtek/mxf-w1700k)
