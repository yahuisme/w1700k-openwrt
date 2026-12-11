# W1700K ImmortalWrt UBI2 Installer

已安装修正版 Chainloader、设备标识为 `gemtek,w1700k-ubi` 且 UBI2 兼容版本为 2.0：升级 ImmortalWrt 或从 OpenWrt 迁移请走 [升级与迁移](../w1700k-first-flash.md#升级与迁移)，无需完整重装。

首次刷机、需要完整重装的救砖，或 UBI2 布局旧／不明的迁移，请走 [首次刷机 / 完整重装（含救砖）](../w1700k-first-flash.md)。完整重装会清除原有系统与配置。

本目录维护 W1700K UBI2 安装脚本，运行 overlay 与正式固件分离。安装逻辑源自 Kenneth Kasilag / hurrian 的 W1700K UBI Installer，按 [GPL-3.0](LICENSE) 保留；本项目维护分区预检、原厂数据校验、写入回读与失败停止机制。

## 硬件要求

仅支持擦除块为 128 KiB、页大小为 2 KiB 的 NAND。规格不符或不明时，不要写入 Chainloader；Installer 的预检在此之后才运行。

如果本机已有可登录的 Linux，且能确认要刷写的 NAND 对应哪个 MTD 设备或分区，可从 `/proc/mtd` 查对应的 `mtdX` 编号，再只读查看 [`/sys/class/mtd/mtdX/erasesize` 和 `/sys/class/mtd/mtdX/writesize`](https://github.com/torvalds/linux/blob/v6.18/Documentation/ABI/testing/sysfs-class-mtd)。本项目预检要求两项分别为 `131072` 和 `2048`（字节）。不要照搬其他设备的编号；无法确认对应 NAND 或读不到这两个值时，仍按规格不明处理。

## 镜像与安装

先构建并封存完整 sysupgrade 与 Chainloader，再复用同次源码、工具链和包，通过原生打包流程生成精简 Recovery 与 Installer。临时环境沿用本仓硬件兼容修复，保留驱动、有线网络、SSH、UBI 与刷写工具，不包含 LuCI、Aurora、项目应用和日常设置。

此步骤位于构建末尾：结束时恢复正式配置、配方、overlay 与输出，随后只收集和发布封存产物，不复用临时 package/rootfs 状态继续构建正式固件。

Installer 自动写入同次构建的完整 sysupgrade，重启后无需再刷升级镜像。内嵌 Recovery 仅用于手动恢复，不会自动安装，默认管理地址为 `192.168.1.1`。

原厂 U-Boot 启动默认配置为 `conf-uboot` 的 Chainloader；Chainloader 明确选择 Linux FIT 的 `config-1`。正式 sysupgrade 的文件系统必须放在 FIT 外部数据区，起始位置和长度均按 4 KiB 对齐；外层 Installer 只使用内置 initramfs，不接受单独的 ramdisk。

Installer 在提示确认前加载并检查原生升级助手，不调用擦写操作。Installer 只接受完整的 `yes` 确认行；UBI 回读用 BusyBox `cmp -n` 比较实际写入长度，不创建内存中的回读副本，也不比较卷的填充字节。

`installer.json` 记录本次内嵌镜像与 Installer 的大小和 SHA-256，随构建记录保存，不作为 Release 附件。它在 Installer 镜像写完后才提交；如果中断只留下镜像，没有该记录，可重试组装。下载区仅发布三个 ITB。

## 隔离测试

在仓库根目录使用系统 Python；需要 root、BusyBox、python3-libfdt、python3-yaml、device-tree-compiler、u-boot-tools：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests/installer -v
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_installer_*.py' -v
```

`TMPDIR` 必须指向可写的私有临时目录。运行测试使用 chroot 内的普通文件模拟设备，擦写、重启、同步和等待均被拦截，不访问主机设备。这些结果不代表真实 NAND 刷写或硬件启动验收。
