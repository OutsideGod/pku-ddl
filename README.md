# pku-ddl

北大教学网作业截止时间提醒。自己部署在电脑或服务器上，定时用 [pku3b](https://github.com/sshwy/pku3b) 读取教学网上的作业，在网页上按截止时间排好，快到期时推送到手机。

<p>
  <img src="docs/screenshots/index.png" alt="作业列表" width="64%">
  <img src="docs/screenshots/mobile.png" alt="手机上的作业列表" width="27%">
</p>

- **一目了然**：按“已截止 / 今天 / 明天 / 7 天内 / 以后”分组，实时倒计时，课程用颜色区分，支持深色模式和手机浏览。
- **按时提醒**：截止前 N 小时推送（默认 5 小时，可以设置多个时间点）。每个时间点只提醒一次；老师延后截止时间会重新提醒；只提醒还没提交的作业，发提醒前会再确认一次提交状态。
- **12 个推送平台**：Bark、ntfy、Gotify、Pushover、Telegram、企业微信、钉钉、飞书、Discord、Server酱、PushPlus 和通用 Webhook，可以同时启用多个。
- **网页上完成所有设置**：教学网账号、推送平台、提醒时间都在设置页填写，不需要改配置文件。
- **pku3b 自动更新**：可以一键下载和更新 pku3b，新版本要先通过兼容检查才会替换。
- **数据只在你自己的机器上**：学号和密码只交给本机的 pku3b 保存，pku-ddl 不经过任何第三方服务器，只向你启用的推送平台发消息。

<p>
  <img src="docs/screenshots/settings.png" alt="推送设置" width="49%">
  <img src="docs/screenshots/settings-dark.png" alt="深色模式" width="49%">
</p>

## 工作原理

```
教学网 ──(pku3b)──> pku-ddl ──> 网页（作业列表、设置）
                       └──────> Bark / ntfy / 企业微信 / …（提醒）
```

pku-ddl 每隔一段时间（默认 15 分钟）运行一次 `pku3b assignment list --all --json`，把结果存进本地 SQLite 数据库，再检查有没有作业到了提醒时间；离下一个提醒时间更近时，会在那一刻准时检查，所以提醒不会因为检查间隔而推迟。pku3b 自己会缓存教学网数据 1 小时，所以不会频繁访问教学网；要发提醒时会跳过缓存重新确认一次，避免提醒已经提交的作业。

## 需要的 pku3b

pku-ddl 用到 pku3b 的两个功能：`assignment list --json`（读取作业）和 `init --password-stdin`（在网页上保存账号）。

官方 pku3b 目前还没有这两个功能，所以 pku-ddl 使用 [OutsideGod/pku3b](https://github.com/OutsideGod/pku3b)：它每隔几小时检查一次官方有没有发布新版本，有就自动加上这两个功能、重新编译并发布（版本号带 `-ddl` 后缀，例如 `0.16.2-ddl`）。pku-ddl 的一键下载和自动更新都从这里获取，不需要自己编译。

也可以自己编译：

```sh
cargo install --locked --git https://github.com/OutsideGod/pku3b --branch pku-ddl pku3b
```

用 Docker 部署时不用操心这一步，镜像里已经包含编译好的 pku3b。

## 部署

### 方式一：Docker（推荐用于服务器）

```sh
git clone https://github.com/OutsideGod/pku-ddl.git
cd pku-ddl
docker compose up -d --build
```

然后打开 <http://127.0.0.1:8080>，在 **设置 → 教学网账号** 里填写学号和密码。

[`compose.yaml`](compose.yaml) 默认只允许本机访问。数据（设置、pku3b 的登录信息和缓存）保存在 Docker 卷里，升级镜像不会丢失。

也可以直接使用构建好的镜像 `ghcr.io/outsidegod/pku-ddl`：

```sh
docker run -d --name pku-ddl --restart unless-stopped \
  -p 127.0.0.1:8080:8080 -v pku-ddl-data:/data \
  ghcr.io/outsidegod/pku-ddl:latest
```

### 方式二：在自己的电脑上运行（Windows / macOS / Linux）

需要 Python 3.11 及以上。Windows 和 macOS 可以从 [python.org](https://www.python.org/downloads/) 下载安装（macOS 自带的 Python 太旧；Windows 安装时勾选 “Add python.exe to PATH”）。

在终端（Windows 上是 PowerShell）里安装：

```sh
# Windows
pip install https://github.com/OutsideGod/pku-ddl/archive/refs/heads/main.zip
# macOS
pip3 install https://github.com/OutsideGod/pku-ddl/archive/refs/heads/main.zip
# Linux（用 pipx 装进独立环境）
pipx install https://github.com/OutsideGod/pku-ddl/archive/refs/heads/main.zip
```

然后启动：

```sh
pku-ddl --open
```

`--open` 会在启动后用浏览器打开 <http://127.0.0.1:8080>，所有操作都在这个网页上完成：

1. **设置 → pku3b 与更新**：点“下载 pku3b”（提供 Windows x64、macOS Apple Silicon 和 Linux x86_64 的预编译版本；其他平台请自行编译，再用 `PKU3B_BIN` 指定）。
2. **设置 → 教学网账号**：填写学号和密码。
3. **设置 → 推送通知**：选择推送平台。

几点说明：

- 提示找不到 `pip` 或 `pku-ddl` 时，Windows 改用 `py -m pip install …` 和 `py -m pku_ddl --open`，macOS 改用 `python3 -m pip install …` 和 `python3 -m pku_ddl --open`。
- 升级：Windows 和 macOS 运行 `pip install --upgrade`（macOS 是 `pip3`）加上面的链接，pipx 运行 `pipx upgrade pku-ddl`；设置了开机自启的，再运行一次 `pku-ddl autostart`，让后台的 pku-ddl 换成新版本。
- 数据保存在 `%LOCALAPPDATA%\pku-ddl`（Windows）或 `~/.local/share/pku-ddl`。自动测试在 Linux、macOS 和 Windows 上都会运行。

### 开机自动运行

在终端里运行的 pku-ddl，关掉终端窗口就停了。想让它登录电脑后自动在后台运行：

```sh
pku-ddl autostart
```

这条命令会立即在后台启动 pku-ddl（不显示窗口），以后每次登录电脑都会自动启动；日志写在数据目录的 `pku-ddl.log` 里。取消：

```sh
pku-ddl autostart --off
```

支持 Windows（登录启动项）、macOS（LaunchAgent）和使用 systemd 的 Linux（用户服务）。如果指定了 `--port` 或 `--data-dir`，写在 `autostart` 后面，后台运行时会沿用。

注意电脑关机或睡眠时 pku-ddl 不会运行，这期间到点的提醒会在电脑醒来后补发。想准时收到每一个提醒，更适合部署在服务器上。

### 方式三：systemd 服务

长期运行在 Linux 服务器上时，可以写一个 systemd 服务（把用户名和路径换成你自己的）：

```ini
# /etc/systemd/system/pku-ddl.service
[Unit]
Description=pku-ddl
After=network-online.target
Wants=network-online.target

[Service]
User=alice
ExecStart=/home/alice/.local/bin/pku-ddl
Environment=PKU_DDL_PORT=8080
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now pku-ddl
```

## 从其他设备访问

pku-ddl 默认只监听 `127.0.0.1`，只有本机能打开。想在手机或其他电脑上查看时：

1. **设置访问密码**：设置环境变量 `PKU_DDL_PASSWORD`，打开页面时需要输入用户名 `admin` 和这个密码。
2. **使用 HTTPS**：通过 Caddy、Nginx 等反向代理，或者 [Tailscale Serve](https://tailscale.com/kb/1312/serve) 访问，不要把 HTTP 端口直接暴露到公网。
3. **告诉 pku-ddl 你访问用的地址**：把 `PKU_DDL_PUBLIC_URL` 设为浏览器里的地址（例如 `https://ddl.example.com`）。通知会附带这个链接；反向代理改写了 Host 头时，pku-ddl 也靠它确认提交设置的请求来自本页面。

## 推送平台

在 **设置 → 推送通知** 里选择平台、填写信息，点“测试”就能收到一条测试消息。可以同时启用多个平台，每个平台单独记录发送状态，一个平台失败不会影响其他平台，下次检查时会自动重试。

| 平台 | 适合 | 需要填写 |
| --- | --- | --- |
| [Bark](https://github.com/Finb/Bark) | iPhone | Bark App 首页的推送地址（可自建服务器），可选铃声 |
| [ntfy](https://ntfy.sh) | Android、桌面 | 服务器地址和 topic |
| [Gotify](https://gotify.net) | Android（自建） | 服务器地址和应用 token |
| [Pushover](https://pushover.net) | iPhone、Android | User key 和应用 token |
| [Telegram](https://core.telegram.org/bots) | Telegram | Bot token 和 chat ID |
| [企业微信](https://developer.work.weixin.qq.com/document/path/91770) | 微信生态 | 群机器人 Webhook |
| [钉钉](https://open.dingtalk.com/document/robots/custom-robot-access) | 钉钉 | 群机器人 Webhook，可选加签密钥 |
| [飞书](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot) | 飞书 | 群机器人 Webhook，可选签名密钥 |
| [Discord](https://support.discord.com/hc/en-us/articles/228383668) | Discord | 频道 Webhook |
| [Server酱](https://sct.ftqq.com) | 微信 | SendKey（支持 Turbo 版和 Server酱³） |
| [PushPlus](https://www.pushplus.plus) | 微信 | Token |
| Webhook | n8n、Home Assistant 等 | 任意 URL，收到 JSON：`source`、`title`、`body`、`urgent`、`click`、`test` |

钉钉和飞书的机器人如果使用“关键词”安全设置，请把关键词设为 `DDL`。

保存后的 token、密钥等不会再显示在页面上，只能更换或清除；推送失败时，错误信息里出现的密钥也会被隐藏。

## pku3b 更新

**设置 → pku3b 与更新** 显示正在使用的 pku3b 版本、它是否支持 pku-ddl 需要的功能，以及官方 pku3b 的最新版本。

- **检查更新**：立即查询有没有新版本。
- **更新**：下载适合本机的预编译版本，先运行检查它是否支持需要的功能，通过后才替换，旧版本保留为 `pku3b.old`；更新后立即用新版本抓取一次。
- **自动更新**：可以选择每 6 小时、每 12 小时（默认）、每天、每 3 天、每周检查一次，或者关闭。有新版本时自动完成上面的步骤。抓取作业失败期间每小时检查一次，因为教学网或统一认证改版后往往要新版 pku3b 才能登录。

官方刚发布新版本时，页面会提示“官方最新为 x.y.z”，带有 pku-ddl 所需功能的版本通常几小时内就会自动构建好。

更新安装在数据目录的 `bin/` 里。如果用 `PKU3B_BIN` 指定了 pku3b，pku-ddl 只提示新版本，不会替换它。服务器访问 GitHub 困难时，可以设置 `HTTPS_PROXY` 环境变量。

## 环境变量

页面上能改的设置都在设置页修改，下面这些只能在启动时指定。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PKU_DDL_HOST` | `127.0.0.1` | 监听地址（Docker 镜像中为 `0.0.0.0`） |
| `PKU_DDL_PORT` | `8080` | 监听端口 |
| `PKU_DDL_PASSWORD` | 空 | 设置后，访问页面和接口需要登录 |
| `PKU_DDL_USERNAME` | `admin` | 登录用户名 |
| `PKU_DDL_PUBLIC_URL` | 空 | 访问页面用的地址，见[从其他设备访问](#从其他设备访问) |
| `PKU_DDL_DATA_DIR` | `~/.local/share/pku-ddl` | 数据目录（Docker 中为 `/data`） |
| `PKU3B_BIN` | 空 | pku3b 路径。留空时使用 pku-ddl 下载的 pku3b，没有则使用 `PATH` 中的 |
| `PKU3B_REPO` | `OutsideGod/pku3b` | 从哪个 GitHub 仓库的 Releases 下载 pku3b |
| `PKU3B_UPSTREAM` | `sshwy/pku3b` | 官方 pku3b 仓库，只用来显示官方最新版本 |
| `PKU3B_TIMEOUT` | `180` | 单次运行 pku3b 的超时时间（秒） |
| `PKU_DDL_TZ` | `Asia/Shanghai` | 教学网使用的时区 |
| `PKU3B_CONFIG`、`PKU3B_CACHE_DIR` | pku3b 的默认位置 | pku3b 自己的配置文件和缓存目录 |

设置页里的选项也可以用 `PKU_DDL_<名称>` 预先指定初始值，例如 `PKU_DDL_THRESHOLDS_HOURS=24,5`、`PKU_DDL_BARK_KEY=…`；在页面上保存过之后以页面上的为准。

## 接口

- `GET /api/deadlines`：JSON 格式的统计和未截止作业列表（`pending`、`overdue`、`within_24h`、`within_7d`、`next_title`、`next_remaining`、`upcoming` 等）。
- `GET /healthz`：健康检查。

例如在 [Homepage](https://gethomepage.dev) 面板上显示：

```yaml
- PKU DDL:
    href: https://ddl.example.com
    icon: mdi-calendar-clock
    widget:
      type: customapi
      url: http://127.0.0.1:8080/api/deadlines
      mappings:
        - field: within_24h
          label: 24 小时内
        - field: pending
          label: 未完成
        - field: next_remaining
          label: 下一个截止
```

## 开发

```sh
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check src tests
.venv/bin/pytest
```

测试使用 [`tests/fake_pku3b.py`](tests/fake_pku3b.py) 代替真正的 pku3b，不会访问教学网，也不会真的发送推送。

增加推送平台只需要在 [`src/pku_ddl/channels.py`](src/pku_ddl/channels.py) 的 `CHANNELS` 里声明字段和发送函数，设置页会自动生成。

## 致谢

- [pku3b](https://github.com/sshwy/pku3b)：北大教学网命令行工具，pku-ddl 的数据来源。
- 平台图标参考了 [Lucide](https://lucide.dev)（ISC 许可证）。

## 许可证

[MIT](LICENSE)
