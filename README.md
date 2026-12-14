# Any Router 多账号自动签到

[![GitHub Actions](https://github.com/millylee/anyrouter-check-in/workflows/PR%20Quality%20Checks/badge.svg)](https://github.com/millylee/anyrouter-check-in/actions)
[![codecov](https://codecov.io/gh/millylee/anyrouter-check-in/branch/main/graph/badge.svg)](https://codecov.io/gh/millylee/anyrouter-check-in)
[![pre-commit.ci status](https://results.pre-commit.ci/badge/github/millylee/anyrouter-check-in/main.svg)](https://results.pre-commit.ci/latest/github/millylee/anyrouter-check-in/main)
[![Python Version](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/downloads/)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![License](https://img.shields.io/github/license/millylee/anyrouter-check-in)](LICENSE)

多平台多账号自动签到，理论上支持所有 NewAPI、OneAPI 平台，目前内置支持 Any Router 与 Agent Router，其它可根据文档进行摸索配置。

推荐搭配使用[Auo](https://github.com/millylee/auo)，支持任意 Claude Code Token 切换的工具。

**维护开源不易，如果本项目帮助到了你，请帮忙点个 Star，谢谢!**

用于 Claude Code 中转站 Any Router 网站多账号每日签到，一次 $25，限时注册即送 100 美金，[点击这里注册](https://anyrouter.top/register?aff=gSsN)。业界良心，支持 Claude Sonnet 4.5、GPT-5-Codex、Claude Code 百万上下文（使用 `/model sonnet[1m]` 开启），`gemini-2.5-pro` 模型。

## 功能特性

- ✅ 多平台（兼容 NewAPI 与 OneAPI）
- ✅ 单个/多账号自动签到
- ✅ 多种机器人通知（可选）
- ✅ 绕过 WAF 限制

## 使用方法

### 1. Fork 本仓库

点击右上角的 "Fork" 按钮，将本仓库 fork 到你的账户。

### 2. 获取账号信息

对于每个需要签到的账号，你需要获取：(可借助 [在线 Secrets 配置生成器](https://millylee.github.io/anyrouter-check-in/))

1. **Cookies**: 用于身份验证
2. **API User**: 用于请求头的 new-api-user 参数（自己配置其它平台时该值需要注意匹配）

#### 获取 Cookies：

1. 打开浏览器，访问 https://anyrouter.top/
2. 登录你的账户
3. 打开开发者工具 (F12)
4. 切换到 "Application" 或 "存储" 选项卡
5. 找到 "Cookies" 选项
6. 复制所有 cookies

#### 获取 API User：

按照下方图片教程操作获得。

### 3. 设置 GitHub Environment Secret

1. 在你 fork 的仓库中，点击 "Settings" 选项卡
2. 在左侧菜单中找到 "Environments" -> "New environment"
3. 新建一个名为 `production` 的环境
4. 点击新建的 `production` 环境进入环境配置页
5. 点击 "Add environment secret" 创建 secret：
   - Name: `ANYROUTER_ACCOUNTS`
   - Value: 你的多账号配置数据

### 4. 多账号配置格式

支持单个与多个账号配置，可选 `name` 和 `provider` 字段：

```json
[
  {
    "name": "我的主账号",
    "email": "account1@example.com",
    "password": "account1_password"
  },
  {
    "name": "备用账号",
    "provider": "agentrouter",
    "email": "account2@example.com",
    "password": "account2_password"
  }
]
```

**字段说明**：

- `email` + `password`：推荐的浏览器登录方式，登录成功后会自动获取 cookies 与用户标识
- `token`：**推荐的访问令牌方式**，站点「设置 → 访问令牌」生成的 PAT，走 `Authorization: Bearer`，不受 session 过期影响
- `cookies` 支持旧版 session 和新版 New API 的 `new_api_refresh`，可填写 JSON 对象或 Cookie 字符串。
- `api_user` 用于旧版 session 的 `new-api-user` 请求头。使用邮箱密码、访问令牌或新版刷新 Cookie 时可省略。
- `provider` (可选)：指定使用的服务商，默认为 `anyrouter`
- `name` (可选)：自定义账号显示名称，用于通知和日志中标识账号

**默认值说明**：

- 如果未提供 `provider` 字段，默认使用 `anyrouter`（向后兼容）
- 如果未提供 `name` 字段，会使用 `Account 1`、`Account 2` 等默认名称
- `anyrouter` 与 `agentrouter` 配置已内置，无需填写

### 访问令牌登录（推荐）

站点启用了访问令牌（PAT）后，无需再维护浏览器会话，直接填令牌即可：

```json
[
  {
    "name": "AnyRouter 主账号",
    "token": "pat_xxxxxxxxxxxxxxxx"
  }
]
```

创建令牌时勾选 **个人资料 → 查看**（`profile:read`）以及 **钱包 → 查看、编辑**（`wallet:read`、`wallet:write`）。New API 站点直接使用 `Authorization: Bearer` 请求，`api_user` 可省略。建议使用专用、可撤销且设有过期时间的令牌。

New API 站点先用 `GET /api/user/checkin` 查询状态，确认今日未签到后才提交一次。已签到的账号会跳过提交。提交结果不明确时，脚本只再查询一次状态。通知中的奖励取自服务端返回的签到奖励字段。

### New API 刷新 Cookie 登录

使用 `/api/user/checkin` 的站点可通过 `new_api_refresh` 换取短期访问令牌。刷新失败时，该账号会停止签到。服务端可能在刷新时轮换 Cookie，脚本不会自动回写 GitHub Secrets。若原值失效，请更新账号配置。定时任务推荐使用专用 PAT。

### 旧版 session cookies 登录

如果使用 session cookies 登录，接下来获取 cookies 与 api_user 的值。

通过 F12 工具，切到 Application 面板，拿到 session 的值，最好重新登录下，该值 1 个月有效期，但有可能提前失效，失效后报 401 错误，到时请再重新获取。

![获取 cookies](./assets/request-session.png)

通过 F12 工具，切到 Network 面板，可以过滤下，只要 Fetch/XHR，找到带 `New-Api-User`，这个值正常是 5 位数，如果是负数或者个位数，正常是未登录。

![获取 api_user](./assets/request-api-user.png)

### 5. 启用 GitHub Actions

1. 在你的仓库中，点击 "Actions" 选项卡
2. 如果提示启用 Actions，请点击启用
3. 找到 "AnyRouter 自动签到" workflow
4. 点击 "Enable workflow"

### 6. 测试运行

你可以手动触发一次签到来测试：

1. 在 "Actions" 选项卡中，点击 "AnyRouter 自动签到"
2. 点击 "Run workflow" 按钮
3. 确认运行

![运行结果](./assets/check-in.png)

## 执行时间

- 脚本每 6 小时执行一次（1. action 无法准确触发，基本延时 1~1.5h；2. 目前观测到 anyrouter 的签到是每 24h 而不是零点就可签到）
- 你也可以随时手动触发签到

## 注意事项

- 请确保每个账号的 cookies 和 API User 都是正确的
- 可以在 Actions 页面查看详细的运行日志
- 支持部分账号失败，只要有账号成功签到，整个任务就不会失败
- 报 401 错误：优先改用 `token` 访问令牌登录；仍用 cookies 的请重新获取，理论 1 个月失效，但有 Bug，详见 [#6](https://github.com/millylee/anyrouter-check-in/issues/6)
- 报 404 错误：内置 AnyRouter 已使用 `/api/user/checkin`。自定义站点仅在上游已升级时，才需要显式设置 `sign_in_path: "/api/user/checkin"`。
- 签到接口返回 HTML、重定向或要求 Turnstile 验证：检查服务地址是否正确，或在站点页面完成签到。脚本会报告接口响应，预检无法确认状态时会停止。
- 请求 200，但出现 Error 1040（08004）：Too many connections，官方数据库问题，目前已修复，但遇到几次了，详见 [#7](https://github.com/millylee/anyrouter-check-in/issues/7)

## 配置示例

### 基础配置（向后兼容）

假设你有两个账号需要签到，不指定 provider 时默认使用 anyrouter：

```json
[
  {
    "cookies": {
      "session": "abc123session"
    },
    "api_user": "user123"
  },
  {
    "cookies": {
      "session": "xyz789session"
    },
    "api_user": "user456"
  }
]
```

### 多服务商配置

如果你需要同时使用多个服务商（如 anyrouter 和 agentrouter）：

```json
[
  {
    "name": "AnyRouter 主账号",
    "provider": "anyrouter",
    "cookies": {
      "session": "abc123session"
    },
    "api_user": "user123"
  },
  {
    "name": "AgentRouter 备用",
    "provider": "agentrouter",
    "cookies": {
      "session": "xyz789session"
    },
    "api_user": "user456"
  }
]
```

## 自定义 Provider 配置（可选）

默认情况下，`anyrouter`、`agentrouter` 已内置配置，无需额外设置。如果你需要使用其他服务商，可以通过环境变量 `PROVIDERS` 配置：

### 基础配置（仅域名）

大多数情况下，只需提供 `domain` 即可，其他路径会自动使用默认值：

```json
{
  "customrouter": {
    "domain": "https://custom.example.com"
  }
}
```

### 完整配置（自定义路径）

如果服务商使用了不同的 API 路径、请求头或需要 WAF 绕过，可以额外指定：

```json
{
  "customrouter": {
    "domain": "https://custom.example.com",
    "login_path": "/auth/login",
    "sign_in_path": "/api/checkin",
    "user_info_path": "/api/profile",
    "api_user_key": "New-Api-User",
    "bypass_method": "waf_cookies",
    "waf_cookie_names": ["acw_tc", "cdn_sec_tc", "acw_sc__v2"]
  }
}
```

**关于 `bypass_method`**：

- 不设置或设置为 `null`：直接使用用户提供的 cookies 进行请求（适合无 WAF 保护的网站）
- 设置为 `"waf_cookies"`：使用 CloakBrowser 打开浏览器获取 WAF cookies 后再进行请求（适合有 WAF 保护的网站）

> 注：`anyrouter` 和 `agentrouter` 已内置默认配置，无需在 `PROVIDERS` 中配置

### 在 GitHub Actions 中配置

1. 进入你的仓库 Settings -> Environments -> production
2. 添加新的 secret：
   - Name: `PROVIDERS`
   - Value: 你的 provider 配置（JSON 格式）

**字段说明**：

- `domain` (必需)：服务商的域名
- `login_path` 指定浏览器登录页面，默认使用 `/login`，内置 AnyRouter 使用 `/sign-in`。
- `console_path` 指定登录后验证会话的控制台，默认使用 `/console`，内置 AnyRouter 使用 `/dashboard`。
- `sign_in_path` (可选)：签到 API 路径。普通自定义站点默认为 `/api/user/sign_in`；内置 AnyRouter 默认为 `/api/user/checkin`；显式设置优先。
- `user_info_path` (可选)：用户信息 API 路径，默认为 `/api/user/self`
- `api_user_key` (可选)：API 用户标识请求头名称，默认为 `new-api-user`
- `bypass_method` (可选)：WAF 绕过方法
  - `"waf_cookies"`：使用 CloakBrowser 打开浏览器获取 WAF cookies 后再执行签到
  - 不设置或 `null`：直接使用用户 cookies 执行签到（适合无 WAF 保护的网站）
- `waf_cookie_names` (可选)：绕过 WAF 所需 cookie 的名称列表，`bypass_method` 为 `waf_cookies` 时必须设置

**配置示例**（完整）：

```json
{
  "customrouter": {
    "domain": "https://custom.example.com",
    "login_path": "/auth/login",
    "sign_in_path": "/api/checkin",
    "user_info_path": "/api/profile",
    "api_user_key": "x-user-id",
    "bypass_method": "waf_cookies"
  }
}
```

**内置配置说明**：

- `anyrouter`：
  - `sign_in_path: "/api/user/checkin"`（启用 New API 状态预检）
  - PAT 直接通过 API 登录。Cookie 登录沿用浏览器会话配置。
- `agentrouter`：
  - `bypass_method: "waf_cookies"`（需要获取 `acw_tc`）
  - `sign_in_path: null`（查询用户信息时自动签到）
  - `use_proxy: true`

**重要提示**：

- `PROVIDERS` 是可选的，不配置则使用内置的 `anyrouter` 和 `agentrouter`
- 自定义的 provider 配置会覆盖同名的默认配置

## 代理配置（可选）

内置的 `agentrouter` 默认 `use_proxy: true`。如果你的运行环境访问该平台不稳定，可以在 GitHub Actions 中配置代理。

在仓库 Settings -> Environments -> production -> Environment secrets 中添加下面**任意一个**：

- `SOFTETHER_VPN_CONFIG`：SoftEther 软件导出的 `.vpn` 文件**完整原文**，保留换行。自动导入连接，建立 VPN，并提供本地 HTTP 代理入口。
- `PROXY_SUBSCRIPTION_URL`：Clash/Mihomo 订阅链接。设置后 workflow 会启动 mihomo 拉取订阅。
- `PROXY_SHARE_LINKS`：直接填写节点分享链接，**一行一个**，可以填多个。设置后 workflow 会启动 sing-box，把所有节点放进一个自动测速分组（`urltest`），由 sing-box 自己选出可用节点。

优先级从高到低为 **`SOFTETHER_VPN_CONFIG` → `PROXY_SUBSCRIPTION_URL` → `PROXY_SHARE_LINKS` → 已有 `CHECKIN_PROXY_URL` → 直连**。选择第一个非空配置，每次只启动一个后端；选中的后端失败后不会逐级尝试其他方式。清空高优先级 Secret 后，下次运行才会选择后面的方式。

### SoftEther VPN：粘贴 `.vpn` 即可接入

1. 在 SoftEther VPN Client Manager 中导出需要的连接；如果询问是否删除用户名和密码，选择**保留认证信息**。
2. 用文本编辑器打开 `.vpn`，复制文件全部内容到 `production` 环境的 Secret **`SOFTETHER_VPN_CONFIG`**。不要额外加引号、代码块，也不要转换成 JSON/Base64。
3. 手动运行 Actions。脚本自动下载并校验固定版本 SoftEther `v4.44-9807-rtm`，导入连接、适配 Linux 虚拟网卡、获取 DHCP/DNS，最后检测代理请求是否成功。

只新增这一个必填 Secret。支持 Windows 导出的 UTF-8 BOM 和 CRLF；服务器、Hub、认证材料和证书校验设置交给 SoftEther 原生导入。GitHub 单个 Secret 上限为 48 KB。导出时移除密码、使用智能卡/交互认证，或依赖导出文件以外的本机证书材料，都不能仅靠这一个 Secret 自动连接。

第一版支持 **Linux x86_64（当前 Ubuntu Actions runner）**，需要 root 或免密 sudo、`/dev/net/tun`，并通过 apt 安装缺失的编译及网络工具。VPN 服务端需要提供 **IPv4 DHCP（地址、掩码、网关、DNS）和可用的目标网络出口**；仅有 Windows 网卡静态 IP 配置的连接不适用。`.vpn` 中指定的上游代理也必须能从 runner 访问。

SoftEther 客户端使用宿主网络建立隧道；HTTP 代理和 DHCP 在独立网络命名空间中运行，其唯一网络出口通过虚拟网卡通往 VPN。DNS 使用 VPN 的 DHCP 配置，该空间关闭 IPv6。宿主机的默认路由、DNS 和防火墙不作修改。VPN 断开后，已发布的代理入口请求会失败，不会绕过 VPN 直连。

沿用 `PROXY_PORT`（默认 `7890`）、`PROXY_TEST_URL` 和 `PROXY_REQUIRED`。SoftEther 准备失败时，`PROXY_REQUIRED=true` 使任务失败；默认 `false` 会清理后继续签到，并清空后续 Actions 步骤的代理地址。不会自动尝试较低优先级配置。日志不输出 `.vpn` 内容或原生客户端的敏感诊断；导入后删除临时 `.vpn`，客户端运行配置保存在仅 root 可访问的目录中。异常退出会清理运行目录，任务结束时 `stop_proxy.sh` 关闭全部进程并删除本次创建的网络资源。

本地 Linux 使用时，先将变量导出到 shell（只写进 `.env` 不会自动启动 VPN），再执行：

```bash
export SOFTETHER_VPN_CONFIG="$(cat /path/to/connection.vpn)"
if PROXY_REQUIRED=true bash scripts/setup_proxy.sh; then
  CHECKIN_PROXY_URL=http://127.0.0.1:7890 uv run checkin.py
fi
bash scripts/stop_proxy.sh
```

示例仅在准备成功后启动签到。支持的是单个导出连接；运行环境已有 SoftEther 客户端占用管理端口 `9930` 时会拒绝启动，避免干扰现有连接。

### 分享链接与已有代理

`PROXY_SHARE_LINKS` 支持两类写法：

- **隧道协议分享链接**：`vless://`、`vmess://`、`trojan://`、`ss://`（Shadowsocks）、`hy2://` / `hysteria2://`（Hysteria2）
- **普通代理服务器**：`socks://` / `socks5://` / `socks4://` / `socks4a://`、`http://` / `https://`，格式为 `协议://用户名:密码@地址:端口`

链接末尾的 `#备注` 会作为节点名，可以省略；解析不了的行会被跳过并打印告警，不影响其它节点。Secret 的值就是普通多行文本，直接粘贴即可：

```
vless://00000000-0000-0000-0000-000000000000@example.com:443?security=tls&sni=example.com&type=ws&path=%2Fws#节点A
ss://YWVzLTI1Ni1nY206cGFzc3dvcmQ=@203.0.113.10:8388#节点B
socks5://user:pass@203.0.113.10:1080#节点C
http://user:pass@203.0.113.10:8080#节点D
```

SOCKS / HTTP 这几类的用户名和密码都可以省略；`socks://` 等同 `socks5://`；`http://` 端口缺省 80，`https://` 缺省 443 并自动启用 TLS（可用 `?sni=` 和 `?insecure=1` 调整）。密码里带 `@` 或 `:` 也能正确解析，不必手动做 URL 编码。

带 `plugin=` 的 Shadowsocks 插件节点（如 `obfs-local`）不支持，会被跳过。

> `https://` 会被当成「HTTPS 代理服务器」来解析，所以不要把订阅链接粘进 `PROXY_SHARE_LINKS` —— 订阅链接请填 `PROXY_SUBSCRIPTION_URL`。

三种自动启动方式都由 `scripts/setup_proxy.sh` 统一分发，在 Actions 中启动成功后写入 `CHECKIN_PROXY_URL`，签到脚本会自动读取。仍按平台的 `use_proxy` 配置决定是否使用代理，默认 `agentrouter=true`、`anyrouter=false`。

本地运行时也可以直接使用已有代理：

```bash
CHECKIN_PROXY_URL=http://127.0.0.1:7890
PROVIDERS={"agentrouter":{"use_proxy":true}}
```

如果使用订阅脚本，默认会用 `https://www.google.com/generate_204` 测试代理连通性；也可以通过 `PROXY_TEST_URL` 覆盖。

## 开启通知

脚本支持多种通知方式，可以通过配置以下环境变量开启，如果 `webhook` 有要求安全设置，例如钉钉，可以在新建机器人时选择自定义关键词，填写 `AnyRouter`。

### 邮箱通知(STMP)

- `EMAIL_USER`: 发件人邮箱地址/STMP 登录地址
- `EMAIL_PASS`: 发件人邮箱密码/授权码
- `EMAIL_SENDER`: 邮件显示的发件人地址(可选，默认: EMAIL_USER)
- `CUSTOM_SMTP_SERVER`: 自定义发件人 SMTP 服务器(可选)
- `EMAIL_TO`: 收件人邮箱地址

### 钉钉机器人

- `DINGDING_WEBHOOK`: 钉钉机器人的 Webhook 地址

### 飞书机器人

- `FEISHU_WEBHOOK`: 飞书机器人的 Webhook 地址

### 企业微信机器人

- `WEIXIN_WEBHOOK`: 企业微信机器人的 Webhook 地址

### PushPlus 推送

- `PUSHPLUS_TOKEN`: PushPlus 的 Token

### Server 酱

- `SERVERPUSHKEY`: Server 酱的 SendKey

### Telegram Bot

- `TELEGRAM_BOT_TOKEN`: Telegram Bot 的 Token
- `TELEGRAM_CHAT_ID`: Telegram Chat ID

### Gotify 推送

- `GOTIFY_URL`: Gotify 服务的 URL 地址（例如: https://your-gotify-server/message）
- `GOTIFY_TOKEN`: Gotify 应用的访问令牌
- `GOTIFY_PRIORITY`: Gotify 消息优先级 (1-10, 默认为 9)

### Bark 推送

- `BARK_KEY`: Bark 应用的 Key（APP 打开时即可看到）
- `BARK_SERVER`: 自建 Bark 服务器地址 (可选，默认: https://api.day.app)

配置步骤：

1. 在仓库的 Settings -> Environments -> production -> Environment secrets 中添加上述环境变量
2. 每个通知方式都是独立的，可以只配置你需要的推送方式
3. 如果某个通知方式配置不正确或未配置，脚本会自动跳过该通知方式

## 故障排除

如果签到失败，请检查：

1. 账号配置格式是否正确
2. cookies 是否过期
3. API User 是否正确
4. 网站是否更改了签到接口
5. 查看 Actions 运行日志获取详细错误信息

## 本地开发环境设置

如果你需要在本地测试或开发，请按照以下步骤设置：

```bash
# 安装所有依赖
uv sync --dev

# 安装 CloakBrowser 浏览器
uv run python -m cloakbrowser install
# 如需使用本地浏览器，可设置 CLOAKBROWSER_BINARY_PATH=/path/to/browser

# 创建 .env 文件并配置（注意：JSON 必须是单行格式）
# 示例：
# ANYROUTER_ACCOUNTS=[{"name":"账号1","email":"your@email.com","password":"your_password"}]
# PROVIDERS={"agentrouter":{"domain":"https://agentrouter.org"}}
# PROXY_SUBSCRIPTION_URL=https://example.com/sub?token=xxx
# PROXY_SHARE_LINKS=vless://uuid@203.0.113.10:443?security=reality&pbk=xxx#节点A
# CHECKIN_PROXY_URL=http://127.0.0.1:7890

# 运行签到脚本
uv run checkin.py
```

## 测试

```bash
uv sync --dev

# 浏览器相关测试或本地登录可安装 CloakBrowser，或设置 CLOAKBROWSER_BINARY_PATH 指向本地浏览器
uv run python -m cloakbrowser install

# 运行测试
uv run pytest tests/

# 查看测试覆盖率
uv run pytest tests/ --cov=. --cov-report=html
```

## 贡献指南

欢迎贡献代码！在提交 Pull Request 之前，请阅读[贡献指南](CONTRIBUTING.md)。

### 代码质量

本项目使用以下工具确保代码质量：

- **Ruff**: 代码风格检查和格式化
- **MyPy**: 静态类型检查
- **Bandit**: 安全漏洞扫描
- **Pytest**: 自动化测试
- **pre-commit**: Git 提交前自动检查

所有 Pull Request 会自动运行以下检查：

- ✅ 代码风格检查（Ruff Lint & Format）
- ✅ 类型检查（MyPy）
- ✅ 安全扫描（Bandit）
- ✅ 测试运行（Pytest）
- ✅ 测试覆盖率报告（Codecov）

### 本地开发

```bash
# 安装开发依赖
uv sync --dev

# 安装 pre-commit 钩子
uv run pre-commit install

# 运行代码检查
uv run ruff check .
uv run ruff format .
uv run mypy .
uv run bandit -r . -c pyproject.toml

# 运行测试
uv run pytest tests/ --cov=.
```

## 免责声明

本脚本仅用于学习和研究目的，使用前请确保遵守相关网站的使用条款.
