#!/bin/sh
set -eu
cd "$(dirname "$0")"
[ -f /etc/openwrt_release ] && [ "$(id -u)" = 0 ] || { echo '请在 OpenWrt 上用 root 运行'; exit 1; }
python3 -c 'import sqlite3, http.server, concurrent.futures, secrets' || {
    echo '请先安装 python3 和 python3-sqlite3'; exit 1;
}
mkdir -p /usr/lib/dc1-control
cp controller.py index.html /usr/lib/dc1-control/
cp dc1-control.init /etc/init.d/dc1-control
chmod 755 /etc/init.d/dc1-control
if [ ! -e /etc/config/dc1control ]; then
    cat > /etc/config/dc1control <<'EOF'
config service 'main'
    option interface 'lan'
EOF
fi
python3 /usr/lib/dc1-control/controller.py setup
/etc/init.d/dc1-control enable
/etc/init.d/dc1-control restart
