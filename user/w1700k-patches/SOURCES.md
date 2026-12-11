# W1700K 补丁说明与来源

以 ImmortalWrt `master` 为基线，只保留必要修复和本机定制。原作者与提交信息见补丁头部。

| 组件 | 补丁 | 用途与来源 |
| --- | --- | --- |
| Airoha | `002`、`940` | CPUFreq 资源与 PLL 回退，不超频；[OpenW1700k][B] |
| Airoha | `745`、`746` | E2 PCS 接收校准、PHY 复位顺序；[OpenW1700k][A] / [后续版本][B] |
| Airoha | `925` | 先写命令再通知 NPU；[OpenWrt #26812 首个提交](https://github.com/openwrt/openwrt/pull/26812/commits/49661833555b360e024950cf0a1466f0cd027cd5) |
| 风扇 | `003` | 只初始化识别到的 NCT7802，写入失败时尝试恢复自动控制；[OpenWrt #26929](https://github.com/openwrt/openwrt/pull/26929) |
| EIP93 | `005` | 补 CBC 软件包依赖；[OpenWrt #26863](https://github.com/openwrt/openwrt/pull/26863) |
| 原生升级 | `006` | W1700K 与同平台机型共用 `fit_check_image`；本项目 |
| mt76 | `911` | 刷新发射功率限制；适配 Yanghan Ye 的 OpenW1700k `0011` |
| mt76 | `913`、`914` | 截断 TX-free 仍完成已处理项的回收；归还 RRO 丢弃路径的缓冲区；[OpenW1700k 原修复][C] / [后续修正][D]（`913`）、本项目（`914`） |
| 无线功率 | `610` | 保留 US 高频 5 GHz 与 6 GHz 的本地规则；[OpenW1700k][A] |
| 无线功率 | `920`、`921` | 非 MLO AP 按 BSS 设置功率、小数 dBm 向零取整；本项目、[OpenWrt `cf4cc7b`](https://github.com/openwrt/openwrt/commit/cf4cc7b5492a1b4e8b3df9a3377cebfb1e80d1f3) |
| 无线扫描 | iwinfo `998`、`999` | 按射频扫描，按实际频率列出功率；基于[原生多射频补丁](https://github.com/openwrt/openwrt/blob/dab12e766366dceb149e70aa1155005b6a571299/package/network/utils/iwinfo/patches/100-multi_radio.patch)及 [OpenW1700k][B] |
| LuCI | `998` | 单 PHY 多射频的信道分析；Gilly1970 |
| watchdog | `001` | 协商超时后同步喂狗周期；本项目 |
| ttyd | `110` | 修复 libwebsockets 5.1 下启动退出；[ttyd #1589](https://github.com/tsl0922/ttyd/pull/1589) |
| 防火墙 | [FullCone](../default/firewall4-fullcone.patch) | 适配原生 FullCone；探测失败或区域有地址限制时回退到普通 masquerade |

- `920` 仅适用于共享 PHY 上的活动射频均为非 MLO AP，不支持 MLO 按链路调功率。`0 dBm` 是固定值，未设置才用自动功率。
- `610` 是对指定频段的规则调整，不代表当地法规许可或实测输出。

[应用顺序与输入检查](../default/custom.sh) · [补丁回归测试](tests/README.md) · [变更历史](https://github.com/yahuisme/w1700k-immortalwrt/commits/main/user/w1700k-patches)

[A]: https://github.com/OpenWRT-fanboy/OpenW1700k/commit/bce05fa86b222741d8afcef2e5468a9481679041
[B]: https://github.com/OpenWRT-fanboy/OpenW1700k/commit/972634e64d19cba0095b662a0bfd9561ebef635c
[C]: https://github.com/OpenWRT-fanboy/OpenW1700k/commit/23df1d78c6476d4a301ecd56aab65f4c6be86542
[D]: https://github.com/OpenWRT-fanboy/OpenW1700k/commit/12650fa28dfedccb20d726780c06c8fa45074b18
