# DC1 插排远程控制台

1.2.10 新增“使用帮助”Tab：在控制台内查看功能、操作步骤、配置迁移、OpenClash 排查和项目地址。

## 1.2.9 菜单入口更新

LuCI「服务 → DC1 插排」使用独立入口页，点击“打开独立控制台”进入当前路由器的 HTTP 8788 服务。菜单不再内嵌控制页面，避免旧 iframe 缓存造成页面和服务版本不同。独立服务需要启用 LAN 网页访问；公网继续使用已配置的 HTTPS 地址。

## 界面预览

下图经过图片编辑脱敏，已遮盖服务地址、主机名、IP 和 MAC，展示设备状态、插孔控制与定时任务。

![DC1 控制台界面（已脱敏）](docs/images/dashboard-redacted.png)

## 1.2.8 配置迁移

顶部“导出配置”下载 JSON，包含设备、插孔名称、定时任务和日志保留天数。“导入配置”选择该文件后覆盖上述配置。导入前在数据目录自动创建 `backup-时间戳.sqlite3`；校验失败时回滚数据库。密码、认证开关、日志及 DHCP 主机名不迁移，目标路由器保留自己的访问设置，主机名重新从 DHCP 租约读取。

设备卡片将状态、主机名、IP、MAC 分行显示。构建安装包时自动统一页面、服务版本。

面向 OpenWrt/ImmortalWRT 的斐讯 DC1 多设备控制系统。通过路由器或其他常开 Linux 主机提供手机网页，实现状态查看、总开关、三个插孔独立控制、定时任务、插孔改名、操作日志和可选密码保护。

当前版本：**1.2.3**

## 功能

- 自动发现并按 MAC 地址管理多台 DC1，IP 变化不影响设备身份；
- 独立显示用户设备名称、DHCP 主机名、当前 IP 和 MAC 地址；
- 实时显示在线状态、最近上报时间和开关状态；
- 总开关、插孔 1/2/3 手动开关；插孔编号固定、名称可修改；
- 按星期和时间执行重复定时任务；
- 操作日志 JSONL 文件、网页查看/下载和按天保留；
- 可选密码保护；LuCI、独立手机网页、HTTPS 反向代理三种访问方式；
- 不依赖 NAS，路由器本身即可运行。

## 技术方案

DC1 主动连接控制服务 TCP 8000。`controller.py` 使用原厂协议完成握手、状态回读和开关控制；网页服务监听 8788，LuCI 通过 rpcd 转发操作。设备以 MAC 为永久标识，状态保存在 SQLite，定时任务按主机本地时间调度。

```text
DC1 ──TCP 8000──> controller.py ──> SQLite
手机/LuCI ──HTTP/HTTPS 8788──> 网页/API ──> rpcd bridge
```

本项目只控制开关状态，不测量功率、电流或温度。

## 项目结构

```text
dc1-control/
├── controller.py          # 协议、HTTP API、状态、定时、日志
├── index.html             # 手机端独立网页
├── luci/                  # LuCI 视图和 rpcd 插件
├── dc1-control.init       # OpenWrt procd 启动脚本
├── build_ipk.py           # 生成 .ipk
├── install-openwrt.sh     # 源码安装脚本
├── test_controller.py     # 控制测试
├── test_settings.py       # 设置、日志、改名、认证测试
├── docs/                  # 专题文档
├── CHANGELOG.md           # 版本记录
└── LICENSE               # MIT
```

## 安装

### LuCI 上传

在「系统 → 软件包 → 上传软件包」上传 `dc1-control_1.2.3-1_all.ipk`。依赖缺失时先更新软件包列表。

### SSH 命令行

```sh
cd /tmp
wget -O dc1-control.ipk https://github.com/happy6310/dc1-control/releases/download/v1.2.3/dc1-control_1.2.3-1_all.ipk
opkg install --force-reinstall /tmp/dc1-control.ipk
/etc/init.d/dc1-control restart
rm -f /tmp/luci-indexcache.* /tmp/luci-modulecache.*
/etc/init.d/rpcd restart
```

检查安装：

```sh
opkg list-installed | grep dc1-control
/etc/init.d/dc1-control status
cat /etc/dc1-control/password
```

### 源码/开发

```sh
python3 -m unittest -v
python3 build_ipk.py
sh install-openwrt.sh
```

## 首次配置

1. 校准路由器时间、时区和 DNS；
2. 将 `smartplugconnect.phicomm.com` 解析到控制主机 LAN 地址；
3. 放行插排网络到控制主机 TCP 8000；
4. 从 LuCI「服务 → DC1 插排」或 `http://路由器IP:8788/` 打开控制台；
5. 添加设备，按发现列表选择 IP/MAC 或手动填写 MAC；
6. 先用空插孔测试手动开关和定时，再连接实际负载。

默认账号为 `dc1`，密码在 `/etc/dc1-control/password`。默认数据目录为 `/etc/dc1-control`。

## 外网访问

推荐 DDNS + HTTPS 反向代理，只暴露 HTTPS 端口，不要把 8000 或 LuCI 直接暴露公网：

```nginx
location / {
    proxy_pass http://127.0.0.1:8788;
    proxy_set_header Host $http_host;
}
```

公网入口必须使用强密码和有效 HTTPS 证书。免密码模式仅适合可信内网。

## 使用技巧

- 设备名称用于房间或用途，插孔名称用于灯、鱼缸、NAS 等负载；
- 设备 IP 可变化，管理身份以 MAC 为准；
- OpenClash 中将 DC1 域名加入 Fake-IP 过滤并直连；
- 升级固件前备份 `/etc/dc1-control`；
- 定时按控制主机本地时间执行，离线期间不会补发错过的动作。

设备卡片中的“设备名称”是用户自定义名称；“主机名”来自路由器 DHCP 租约，只读；IP 是当前地址；MAC 是唯一身份。若 DHCP 没有提供主机名，页面显示“未提供”，不会影响控制。

## 常见问题

### 页面没有版本号或“改名”按钮

```sh
rm -f /tmp/luci-indexcache.* /tmp/luci-modulecache.*
/etc/init.d/rpcd restart
/etc/init.d/uhttpd restart
```

然后重新登录 LuCI。独立页面可用 `http://路由器IP/luci-static/resources/dc1-control/index.html?v=1` 验证。

### `Unexpected token '<' ... is not valid JSON`

通常是直接打开了静态页面，或 LuCI 外层页面仍是旧缓存。请从 LuCI 菜单进入并清理缓存。

### 设备离线

检查 DNS、TCP 8000、OpenClash 代理和日志：

```sh
logread -e dc1-control
ss -lnt | grep -E '8000|8788'
```

### OpenClash 中配置 DC1 自动发现

如果执行 `nslookup smartplugconnect.phicomm.com` 返回 `198.18.x.x`，说明域名被 Fake-IP 接管，DC1 不会连接到控制服务。请在 LuCI 中打开：

```text
服务 → OpenClash → 覆写设置 → DNS设置
```

勾选 **Fake-IP-Filter**，在列表最后添加：

```text
# DC1
smartplugconnect.phicomm.com
```

保存并应用 OpenClash 配置，然后重启 DNS 或 OpenClash。再次检查：

```sh
nslookup smartplugconnect.phicomm.com
```

结果应返回路由器 LAN 地址（例如 `192.168.10.1`），不能是 `198.18.x.x`。如果仍未生效，先重启 OpenClash，再断电重启 DC1，等待 10～30 秒后刷新“添加设备”。

### 依赖缺失

确认固件有 `python3` 和 `python3-sqlite3`；极简固件需手动安装依赖。

### 忘记密码

```sh
cat /etc/dc1-control/password
```

## 适用环境与限制

推荐 OpenWrt/ImmortalWRT、Python 3.8+、带 SQLite 的固件；也可运行在 Debian/Ubuntu 等常开 Linux。控制服务需要持续运行，但不需要 NAS。不同 DC1 固件或第三方硬件可能存在协议差异。

## 开发与发布

```sh
python3 -m unittest -v
python3 build_ipk.py
```

GitHub Actions 运行测试并构建安装包，版本标签使用 `vX.Y.Z`，安装包发布在 GitHub Releases。项目采用 [MIT License](LICENSE)，更新记录见 [CHANGELOG.md](CHANGELOG.md)，OpenClash 专题见 [docs/openclash.md](docs/openclash.md)。
