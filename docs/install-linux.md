# Linux 安装与 systemd

适用 Ubuntu / Debian / Fedora / Arch 等主流发行版。

## 1. 依赖

Ubuntu / Debian：

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip curl
```

Fedora：

```bash
sudo dnf install -y python3 python3-virtualenv
```

确认 Python 版本：

```bash
python3 --version   # 需要 3.10 及以上（OCR 组件支持 3.10–3.13）
```

## 2. 放置目录

建议放在 `/opt/local-ai-workbench`：

```bash
sudo mkdir -p /opt
sudo chown "$USER":"$USER" /opt
git clone <仓库地址> /opt/local-ai-workbench
cd /opt/local-ai-workbench
```

## 3. 启动

```bash
chmod +x start.sh
./start.sh
```

默认监听 `0.0.0.0:9100`，日志在 `data/logs/`。

```bash
./stop.sh
./restart.sh
PORT=9200 ./start.sh
```

## 4. systemd 常驻

最省事：打开管理控制台 →「部署」页 → 点 **开启开机自启**。以 root 运行时写系统级 unit，普通用户运行时写用户级 unit 并尝试 `enable-linger`；没有 systemd 时自动退回 `crontab @reboot`。

桌面图标：有图形桌面（GNOME/KDE 等）时，第一次正常启动会在 `~/Desktop` 生成一个 `.desktop` 启动器（右键/菜单内含「打开前台 / 打开后台」动作）并同步到应用菜单；旧版本留下的两个 `.desktop` 图标会自动清理。纯服务器没有图形桌面时不写桌面文件，控制台「部署」页会直接给出前台和后台地址，以及局域网访问地址。

手动方式：仓库带 `deploy/local-ai-workbench.service` 模板和安装脚本。

```bash
sudo bash scripts/install-systemd.sh /opt/local-ai-workbench
```

脚本会创建虚拟环境、安装依赖、写入 `/etc/systemd/system/local-ai-workbench.service` 并启动。

### 4.1 沙箱加固与可写目录

单元模板 `deploy/local-ai-workbench.service` 默认做了三件事：

- `ProtectSystem=full`：`/usr`、`/boot`、`/etc` 只读；
- `ReadOnlyPaths=<程序目录>`：程序目录整体只读（代码、venv、前端静态文件在运行期不可改写）；
- `ReadWritePaths=data models llama platforms`：运行期唯一允许写的四类目录。systemd 中
  `ReadWritePaths` 优先于 `ReadOnlyPaths`，所以这四个子目录是只读根里的例外。

如果把数据目录挪到程序目录之外（例如 `WORKBENCH_DATA=/srv/wb-data`），必须同时把
`/srv/wb-data` 加进 `ReadWritePaths`，否则写库、写日志会直接 `EROFS`。
控制台「部署」页一键开启自启生成的单元与仓库模板保持同一套规则。

> 状态说明：以上是单元模板的静态约定，由 `tests/test_t25_linux_unit_readonly.py`
> 离线校验（占位符替换、只读根、可写例外、无私密信息）。真实主机上 `ReadOnlyPaths`
> 是否真的返回 `EROFS`、开机自启是否真的拉起，仍需要在有 PID1 systemd 的主机上验收；
> T25 轮次因只有容器环境（PID1 不是 systemd）这部分保持 BLOCKED。

手动方式：

```bash
sudo cp deploy/local-ai-workbench.service /etc/systemd/system/
sudo editor /etc/systemd/system/local-ai-workbench.service
```

把 `User`、`WorkingDirectory`、`ExecStart` 改成实际路径，然后：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now local-ai-workbench
sudo systemctl status local-ai-workbench
```

查看日志：

```bash
journalctl -u local-ai-workbench -f
```

## 5. Nginx 反向代理（可选）

```nginx
server {
    listen 80;
    server_name ai.example.com;

    client_max_body_size 200m;

    location / {
        proxy_pass http://127.0.0.1:9100;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 300s;
    }
}
```

上公网请加 TLS（Certbot 或云厂商证书），并先阅读 [安全部署](security.md)。

## 6. 防火墙

只给局域网：

```bash
sudo ufw allow from 192.168.1.0/24 to any port 9100
```

公网：

```bash
sudo ufw allow 443/tcp
```

不要直接把 `9100` 暴露到公网。

## 7. 升级

```bash
sudo systemctl stop local-ai-workbench
cp -a data "data-backup-$(date +%Y%m%d)"
git pull
sudo bash scripts/install-systemd.sh /opt/local-ai-workbench
```

数据库迁移在启动时自动执行。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| `python3 -m venv` 报 ensurepip | 安装 `python3-venv` |
| 端口占用 | `PORT=9200 ./start.sh` 或改 service 的 `--port` |
| 权限错误 | 整个目录归运行用户，不要用 root 跑前台 |
| 上传大文件 413 | 调大 Nginx `client_max_body_size` |
| 模型在另一台机器 | 填局域网地址，确认对方监听 `0.0.0.0` 且放行端口 |

## 8. 实机验收记录（Ubuntu 22.04.5 LTS x86_64）

以下结论来自 T8 阶段在 Ubuntu 22.04.5 / x86_64 / Python 3.12.11 上的真实部署，不是容器或模拟结果。

### 8.1 从 zip/压缩包解压后必须先补可执行位

GitHub 归档包（`codeload`/`releases` 的 zip）不保留权限位，解压后直接执行会报 `Permission denied`：

```bash
chmod +x *.sh update.command open.sh
```

升级回滚（`./update.sh --restore`）恢复的备份同样是 zip 内容，回滚之后如果还要继续执行 `update.sh`，仍需要再补一次可执行位。

### 8.2 自定义端口在升级后保持

运行端口以 `data/workbench.port` 为准，`data/config.json` 的 `port` 只是默认值。用 `PORT=9400 ./start.sh` 启动的实例，升级后仍在 9400 监听。

从 **0.21.12.0 及更早** 的版本首次升级时，升级执行器由旧版本自身复制运行，旧版只读 `config.json`，自定义端口会回落到默认 9100。升级到含该修复的版本之后，再升级即正常保留端口。

### 8.3 数据库损坏时服务拒绝启动

把 `data/workbench.db` 截断后启动，服务不会静默重建空库，而是直接报错退出：

```text
sqlite3.DatabaseError: database disk image is malformed
ERROR:    Application startup failed. Exiting.
```

此时用 `data/updates/backups/` 里的备份或 `data-backup-*` 覆盖 `data/workbench.db`，再 `./start.sh` 即可恢复；恢复后 `PRAGMA quick_check` 返回 `ok`，历史会话与上传文件均可继续访问。

### 8.4 本地模型（llama.cpp + GGUF）部署位置

把 llama.cpp 产物放到 `platforms/` 下即可，例如 `platforms/llama.cpp/bin/llama-server`，启动：

```bash
cd platforms/llama.cpp
LD_LIBRARY_PATH=$PWD/bin ./bin/llama-server \
  -m /path/to/model.gguf --host 127.0.0.1 --port 18300 -c 2048 -t 2 --no-webui
```

在控制台「模型」里新增 OpenAI 兼容 Provider，`base_url` 填 `http://127.0.0.1:18300/v1` 即可。2 vCPU 纯 CPU 跑 Qwen2.5-0.5B-Instruct Q4_K_M：首字约 0.34 s、单轮 0.8 s、第二轮携带上下文 0.57 s。

`platforms/` 已在 `deploy/local-ai-workbench.service` 的 `ReadWritePaths` 中，systemd 以 `ProtectSystem=full` 运行时仍可写入。

### 8.5 6 小时长稳与整机重启后的恢复（2026-12-21）

在 2 vCPU / 3.9 GiB 的 Ubuntu 22.04.5 x86_64 上，`v0.21.12.0` + llama.cpp（Qwen2.5-0.5B Q4_K_M）连续运行 6 小时（02:05:32 → 08:05:32，360 个 60 秒样本）：

- 0 个失败样本；`/api/health`、首页、控制台、会话列表、上传下载回读、只读 `PRAGMA quick_check` 全部正常，SSE 72/72 `status=ok`。
- 服务进程 PID 全程未变、无重启；CPU 累计 33.9 s（约 0.16% 单核）；RSS 101.9 → 112.5 MiB，逐小时增速递减，6 小时内未见平台期，24 小时观察仍需补做。
- 数据库消息数增长与 SSE 轮次严格吻合（82 → 226，72 轮 × 2 条），说明流式落库无丢失。

同一实例还经历了 1 次**平台侧非计划整机重启**（进程被强制终止后主机重启，无优雅退出）：重启后 `PRAGMA quick_check=ok`，`data/workbench.db-wal` 中的 45 KB 未提交事务被正常回放，会话与消息完整，重新启动 `./start.sh`、登录、上传下载与真实对话均正常。据此可以确认：进程被强制终止不会导致库损坏，但**这不等于断电测试**，断电/掉盘场景仍需独立设备验证。

注意：`systemd` 守护与开机自启在无 PID1 systemd 的环境里无法验证；该环境下主机重启后服务不会自动拉起，需手工 `./start.sh`（或由宿主平台守护）。
