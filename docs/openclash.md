# 路由器上 DC1 已添加却离线：OpenClash Fake-IP 排查与修复

**长期修复的目标是让每台 DC1 重新查询 `smartplugconnect.phicomm.com` 时得到 `192.168.1.1`，并直接连接该地址的 TCP 8000。** 把这条域名映射保存在 dnsmasq 和实际处理设备查询的 OpenClash 配置中，新添加的原厂 DC1 也能使用。手机控制台访问的是另一个端口。

## 已验证的现象

原厂插排手动添加后显示离线，控制服务正常监听。电脑查询域名得到路由器内网 IP，但插排实际访问缓存的 Fake-IP，流量进入 Clash 的透明代理端口。按设备 MAC、Fake-IP 网段和 TCP 8000 添加本地转发后，插排恢复状态回报。应进一步验证设备重新解析后直接连接真实内网地址。

以下 IP 与 MAC 均为通用示例，请替换为本机参数。

## 长期配置：给这个域名返回本地服务地址

1. 在 **网络 → DHCP/DNS → 主机名** 核对 `smartplugconnect.phicomm.com → 192.168.1.1`。本次该查询已经正确，已有记录保留一份即可。若以后把控制服务迁到别的主机，此处和下面的 Hosts 一起改为新地址。
2. 在 **服务 → OpenClash → 覆写设置** 找到 **自定义 Hosts**，启用后将下面这一行合并到现有 Hosts 映射。如果编辑器已有 `hosts:`，放到它下面并与其他条目对齐。覆写会在重新生成运行配置时合并，适合有订阅更新的路由器。配置生效后应有 `dns.use-hosts: true`。不同版本的菜单名略有差异，可用下方的查询结果验收。[OpenClash 的 Hosts 合并实现](https://github.com/vernesong/OpenClash/blob/master/luci-app-openclash/root/usr/share/openclash/yml_change.sh)

   ```yaml
   smartplugconnect.phicomm.com: 192.168.1.1
   ```

3. 查看当前 **Fake-IP 过滤模式**，沿用已有模式和其他条目。按下表为这个精确域名保留真实 IP。[Mihomo 过滤模式说明](https://wiki.metacubex.one/config/dns/)

   | 当前模式 | 操作 |
   | --- | --- |
   | blacklist（默认黑名单） | 在 Fake-IP 过滤列表中增加一项 `smartplugconnect.phicomm.com`。若编辑框是 YAML 列表，写成 `- smartplugconnect.phicomm.com`。 |
   | rule | 在能匹配该域名的通用规则和 `MATCH` 前加 `DOMAIN,smartplugconnect.phicomm.com,real-ip`。 |
   | whitelist（白名单） | 只有命中列表的域名会获得 Fake-IP。核对该域名和覆盖它的通配条目，确保它不命中。 |

4. 保存到 OpenClash **持久覆写**并应用。设备网络的 DHCP DNS 应指向路由器。若设备位于单独的 IoT 网络，从该网络也做一次下节的查询，并确认其防火墙允许到控制服务的 TCP 8000。现有配置里的 7874 是 OpenClash DNS 端口，以实际监听值为准。[OpenClash 项目](https://github.com/vernesong/OpenClash)

## 验收：检查 DNS、设备新连接和状态回报

先从同一 LAN 的电脑测试实际发给客户端的答案：

```sh
dig @192.168.1.1 smartplugconnect.phicomm.com A +short
```

再在路由器本机直接查询 OpenClash DNS。若路由器装有 dig，可执行：

```sh
dig @127.0.0.1 -p 7874 smartplugconnect.phicomm.com A +short
```

两处期望都只有 `192.168.1.1`。如果电脑查询正确而核心仍返回 `198.18.x.x`，先复查有效配置中的 Hosts 和过滤模式。只在核心监听 LAN 且允许本地访问时，才可以从电脑直接查询 7874。

让插排重新建立连接。若设备继续缓存旧地址，可在下游用电设备允许短暂断电时逐台重启插排。无需恢复出厂设置。然后在路由器终端查看连接的**原始方向**和控制服务的状态：

```sh
grep -E 'ESTABLISHED src=192[.]168[.]1[.](101|102) dst=' /proc/net/nf_conntrack | grep 'dport=8000 '
ubus call dc1-control state
```

- 每台的新连接都应出现 `src=设备IP dst=192.168.1.1 ... dport=8000`。原始目标仍是 `198.18.x.x` 时，即便页面显示在线，设备也还在依赖临时转发。
- 在「服务 → DC1 插排」观察连续两次回报。两张卡都应显示「在线」，上报时间继续前进，四个开关显示开或关。到这一步即可验证状态，无需切换实际负载。
- 下次正常更新订阅或重启后再抽查。后续增加第三台时，先检查它获得的 DNS 和实际目的地址；域名级修复适用于新设备。

## 已验证的临时恢复与撤销

本次对 `br-lan` 上上述两台设备发往 `198.18.0.0/16` 的 TCP 8000 添加了定向转发。该规则先于 OpenClash 的透明代理执行，目的地址改为 `192.168.1.1:8000`。此处为运行时规则，重启后需要重新加载。 路由器重启或防火墙重载后，运行时规则可能消失。

如果需要在设备消化旧 DNS 缓存期间跨重启保留规则，可先确认 `fw4 print` 包含 `/etc/nftables.d/*.nft`，然后新建 `/etc/nftables.d/90-dc1-cached-address.nft`，内容如下。该目录的片段位于 `table inet fw4` 内部。

```nft
chain dc1_cached_address {
    type nat hook prerouting priority -175; policy accept;
    iifname "br-lan" ether saddr { 02:00:00:00:00:01, 02:00:00:00:00:02 } ip daddr 198.18.0.0/16 tcp dport 8000 counter dnat ip to 192.168.1.1:8000
}
```

用 `fw4 check` 校验完整配置；校验通过后再在合适时间重载防火墙。查看运行中的计数器可用 `nft list chain inet fw4 dc1_cached_address`。若本机 Fake-IP 地址范围、控制主机、接口或设备 MAC 有变化，需相应调整。

两台均已直接连接真实 IP 后，可撤掉这个过渡规则。若创建了以上片段，将它移出 `/etc/nftables.d/`，再执行 `fw4 check`。未创建片段时可直接删除本次运行中的专用链：

```sh
nft flush chain inet fw4 dc1_cached_address
nft delete chain inet fw4 dc1_cached_address
```

再次检查新连接及回报时间。需要撤销 DNS 改动时，在同一个持久覆写中移除本次添加的域名项，保存并应用；保留其他域名和代理设置。
