"""ImmortalWrt first-flash guide; no network or device writes."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
RELEASES = 'https://github.com/yahuisme/w1700k-immortalwrt/releases?q=W1700K-ImmortalWrt-'
GUIDE = 'w1700k-first-flash.md'


class InstallerDocsTest(unittest.TestCase):
    def test_immortalwrt_has_a_complete_guide(self):
        readme = (ROOT / 'README.md').read_text()
        installer_readme = (ROOT / 'installer/README.md').read_text()
        self.assertTrue((ROOT / GUIDE).is_file(), GUIDE)
        text = (ROOT / GUIDE).read_text()
        self.assertIn(f']({GUIDE})', readme)
        self.assertIn(f'](../{GUIDE})', installer_readme)
        routing, reinstall = installer_readme.split('\n\n')[1:3]
        self.assertIn(f'](../{GUIDE}#升级与迁移)', routing)
        self.assertIn('## 升级与迁移\n', text)
        for requirement in ('修正版 Chainloader', 'gemtek,w1700k-ubi', '2.0', '无需完整重装'):
            self.assertIn(requirement, routing)
        self.assertIn('布局旧／不明', reinstall)
        self.assertIn('完整重装会清除原有系统与配置', reinstall)
        self.assertIn('[PuTTY 中文版](https://github.com/larryli/putty)', text)
        self.assertIn('[Tftpd64 官方下载](https://github.com/PJO2/tftpd64/releases/)', text)
        self.assertIn('# W1700K ImmortalWrt', text)
        self.assertIn(RELEASES, readme)
        self.assertIn(RELEASES, text)
        self.assertIn('[返回项目首页](README.md)', text)
        self.assertEqual(re.findall(r'^## ([1-4])\. ', text, re.M), ['1', '2', '3', '4'])
        for suffix in ('chainload-uboot', 'initramfs-installer', 'squashfs-sysupgrade'):
            self.assertIn(f'immortalwrt-airoha-an7581-gemtek_w1700k-ubi-{suffix}.itb', text)
        self.assertNotIn('openwrt-airoha-an7581-', text)
        for value in ('192.168.8.1', '`root`', '初始密码：留空', '不接 VCC',
                      '必须使用 3.3V TTL', '0x100000', '下载失败时不要擦写',
                      'Boot installer via TFTP.', '同一次发布',
                      'flash erase 0x600000 0x100000',
                      'flash write 0x600000 0x100000 0x89000000'):
            self.assertIn(value, text)
        self.assertTrue(text.endswith('\n'))
        self.assertNotIn('/releases/latest', text)
        self.assertNotIn('w1700k-ubi2-installer', text)
        self.assertNotRegex(text, r'(?:0\. Exit|\d+\. Boot installer via TFTP)')
        self.assertIn('# W1700K ImmortalWrt 首次刷机 / 完整重装（含救砖）\n', text)
        self.assertIn('在原厂 U-Boot 中刷入 Chainloader，再启动 Installer 安装系统', text)
        self.assertIn('无法进入原厂 U-Boot 时，本教程不适用', text)
        self.assertIn('会清除原有系统与配置', text)
        self.assertIn('UBI2 兼容版本为 2.0', text)
        preparation = text.split('## 1. 准备', 1)[1].split('## 2.', 1)[0]
        self.assertIn('](installer/README.md#硬件要求)', preparation)
        self.assertNotRegex(preparation, r'\b(?:128|256) KiB\b|NAND 芯片的数据手册')
        self.assertNotRegex(text, r'跳过|只执行|只需第二个|mtd list')
        flash, _ = text.split('### 写入 Chainloader', 1)[1].split('### 启动 Installer', 1)
        self.assertIn('不能在替换版 U-Boot 中执行', flash.split('```', 1)[0])
        self.assertIn('已有 `bootcmd_orig` 就保留原值', flash)
        self.assertIn('确认 Chainloader 写入成功后才执行 `saveenv`', flash)
        self.assertIn('确认 `saveenv` 成功、Tftpd64 正在运行且目录中有 Installer，再重启', flash)
        blocks = re.findall(r'```text\n(.*?)\n```', flash, re.S)
        self.assertEqual(len(blocks), 3)
        self.assertEqual(blocks[0].splitlines(), ['setenv serverip 192.168.1.10', 'setenv ipaddr 192.168.1.1'])
        self.assertEqual(blocks[1], 'tftpboot 0x89000000 tclinux.bin')
        self.assertIn('本次发布的 Chainloader 改名为 `tclinux.bin`', flash)
        self.assertIn('此时不要执行 `saveenv`，后续保存启动命令时可能会一并保存这两个地址', flash)
        self.assertIn('bootcmd=flash read 0x600000 0x100000 $loadaddr; bootm', flash)
        self.assertIn('有截断、缺项或多余引号时不要擦写', flash)
        self.assertEqual(blocks[2].splitlines(), [
            r'setenv one flash read 0x600000 0x100000 \$loadaddr',
            'setenv two "; bootm"', 'setenv bootcmd "$one$two"',
            'printenv bootcmd',
            'flash erase 0x600000 0x100000', 'flash write 0x600000 0x100000 0x89000000', 'saveenv', 'reset',
        ])
        self.assertIn('无论以前是否刷过，均逐行执行', flash)
        self.assertIn('每步确认成功后再继续；如有报错，停在原厂 U-Boot，不要重启', flash.split(blocks[2], 1)[0])
        self.assertIn('断电重启，再次中断原厂启动，重设两个临时 IP', text.split('**TFTP 失败**', 1)[1])
        installer = text.split('### 启动 Installer', 1)[1].split('## 4.', 1)[0]
        self.assertIn('执行 `reset` 前，从 TFTP 目录移除临时的 `tclinux.bin`', flash.split(blocks[2], 1)[0])
        self.assertIn('默认只有约 3 秒；立即用方向键', installer)
        self.assertIn('重启进入 Chainloader 菜单即可，无需重刷', installer)
        self.assertIn('只放这次下载的两个文件', text)
        filename = 'immortalwrt-airoha-an7581-gemtek_w1700k-ubi-initramfs-installer.itb'
        self.assertIn(f'`{filename}`', installer)
        self.assertIn('不要使用之前下载的文件', installer)
        self.assertLess(installer.index('确认加载的是本次下载的 Installer'),
                        installer.index('`yes` 并按 Enter'))
        for value in ('`yes` 并按 Enter', 'DHCP 获得的 IPv4 默认网关', 'TTL 串口启动日志'):
            self.assertIn(value, text)
        self.assertIn('## 硬件要求\n', installer_readme)
        self.assertIn('擦除块为 128 KiB、页大小为 2 KiB', installer_readme)
        self.assertIn('规格不符或不明时，不要写入 Chainloader', installer_readme)
        retired_guide = 'w1700k-openwrt-first-flash.md'
        self.assertFalse((ROOT / retired_guide).exists())
        self.assertNotIn(retired_guide, readme + installer_readme)
        self.assertNotIn('releases?q=W1700K-OpenWrt-', text + readme)
        self.assertIn('`chainload-uboot.itb` | 在原厂 U-Boot 中首次刷入或重刷 Chainloader |', readme)
        self.assertNotRegex(readme, r'(?m)^## (?:首次刷机|日常升级|升级与迁移)')

    def test_from_openwrt_route_depends_on_layout_not_distribution(self):
        readme = (ROOT / 'README.md').read_text()
        guide = (ROOT / GUIDE).read_text()
        routing, _, _ = guide.partition('## 1. 准备\n')
        upgrade = guide.split('## 升级与迁移\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('旧分区布局或布局不明', routing)
        self.assertIn('](#升级与迁移)', routing)
        self.assertIn(f']({GUIDE}#升级与迁移)', readme)
        for value in ('修正版 Chainloader', '`gemtek,w1700k-ubi`', 'UBI2 兼容版本为 2.0',
                      '旧布局或布局不明', '从 OpenWrt 迁移时不保留配置，也不要整包恢复旧配置',
                      '`sysupgrade -T -n <镜像路径>`', '仅校验，不刷写', '校验失败时不要强制刷写'):
            self.assertIn(value, upgrade)
        self.assertNotIn('不要使用 sysupgrade', guide)


if __name__ == '__main__':
    unittest.main()