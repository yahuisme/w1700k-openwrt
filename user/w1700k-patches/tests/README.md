# W1700K ImmortalWrt 补丁回归测试

从仓库根目录运行，需要 Python 3、Bash、GNU patch 和 Node.js。共享测试环境通过同一个内存硬限不超过 4 GiB、禁用 swap 的 cgroup 串行运行：

```sh
/opt/test-tools/bin/run-bounded-test /opt/test-tools/run-in-repo "$PWD" \
  python3 -m unittest discover -s user/w1700k-patches/tests -v
```

除 regdb 完整回放外，以下测试使用仓库内的固定夹具，不需要额外下载：

| 测试 | 校验范围 |
| --- | --- |
| `test_patch_integrity.py` | 对照最后一版双基座提交中已发布的 ImmortalWrt 补丁清单，核对 25 个保留补丁的路径和 SHA-256；有意修改时，先核对上游和行为回归，再更新对应摘要。 |
| `test_hostapd_context.py` | `920` 在固定旧、新源码上零 fuzz 应用；增删行和旧版输出不变，保留新版关闭流程。清单中的 OpenWrt 与 ImmortalWrt 修订均为历史源码来源。 |
| `test_txpower_retry.py` | `911` 每次收到有效 BSS 功率通知都刷新；相同用户设置不一定产生新通知，不做自动重试。 |
| `test_txfree_cleanup.py` / `test_rro_cleanup.py` | `913` 截断消息时完成已有回收与唤醒；`914` 在丢弃或 skb 分配失败时归还缓冲区。 |
| `test_iwinfo_scan.py` | 在固定 iwinfo 与官方 `100-multi_radio.patch` 上回放 `998` / `999`，校验 radio 选择、临时 STA 扫描与确切频率的功率列表。 |
| `test_channel_analysis.py` | 执行实际 LuCI 扫描和 RPC 分批路径，校验本机频率、邻居缓存和 band tab。可用 `LUCI_CHANNEL_SOURCE` 指定与夹具字节匹配的 `modules/luci-mod-status`。 |
| `test_watchdog_timeout.py` | `001` 的 timeout / frequency 协商、挂起定时器、停止/恢复和 last-confirmed 回退。 |

夹具清单保留原始修订和校验和；历史 OpenWrt 输入用于重放已验证的源码差异，不代表继续构建 OpenWrt。测试应用补丁或测试源码契约和模型，不编译或运行内核 C，不进行真实射频扫描、ioctl 或硬件操作。

## regdb 完整回放

提供未定制的 ImmortalWrt 源码（含 regdb 配方和官方补丁）及配方指定的源码归档；省略两个变量时跳过此项。

```sh
/opt/test-tools/bin/run-bounded-test /opt/test-tools/run-in-repo "$PWD" \
  env REGDB_SOURCE_IMMORTALWRT=/path/to/pristine/immortalwrt \
  REGDB_ARCHIVE=/path/to/wireless-regdb.tar.xz \
  python3 -m unittest discover -s user/w1700k-patches/tests -p test_regdb.py -v
```

测试校验归档的 `PKG_HASH`，在临时目录执行 `user/default/custom.sh` 的 regdb 复制与移除步骤，确认只替换原生 `600-custom-change-txpower-and-dfs.patch`，然后零 fuzz 应用补丁链。当前链与旧 ImmortalWrt 链的完整 `db.txt` 必须逐字节一致。

历史 `610` 夹具原样提取自 [packages 集中补丁基线 `14cc379`](https://github.com/yahuisme/packages/commit/14cc379984cc45cf10c6ce228fb44944bfa4f6af) 中的 ImmortalWrt 快照。测试核对解压后的补丁字节，不依赖旧 checkout。

## 构建路径回归

在仓库根目录直接测试已签入的 `user/default`；不需要发行版选择器。`tests/test_native_fixes.py` 和 `tests/test_mt76_payloads.py` 用固定源码回放平台修复与 mt76 前置补丁和本地补丁链。`tests/test_shared_patch_source.py` 检查实际 customization 路径；完整源码回放需按测试提供的源码输入。`tests/test_immortal_firewall4.py` 检查 `user/default/firewall4-fullcone.patch`，零 fuzz 与模板回放需精确 firewall4 源码、原生配方和补丁及 `ucode`。各测试的输入说明见其代码。源码及夹具验证不替代固件构建或实机验收。
