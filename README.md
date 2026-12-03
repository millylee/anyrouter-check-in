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
- ✅ 适配新版 NewAPI：Bearer JWT、`/api/user/checkin` 与服务端签到状态
- ✅ 钱包/个人资料页按钮兜底（Turnstile 或定制前端）
- ✅ 多种机器人通知（可选）
- ✅ 绕过 WAF 限制

## 使用方法

### 1. Fork 本仓库

点击右上角的 "Fork" 按钮，将本仓库 fork 到你的账户。

### 2. 获取账号信息

AnyRouter 自 2026-11 升级到新版 NewAPI：面板不再使用旧 `session` Cookie，也不再要求 `New-Api-User` 请求头。每个 AnyRouter 账号准备**用户名/邮箱 + 密码**即可，脚本会用浏览器登录、取得短期 Bearer，并在同一浏览器上下文中查询签到状态与提交签到；token 只保存在本次运行内存中。

只有 AgentRouter 或仍运行旧版 `/api/user/sign_in` 的站点才需要 `cookies` + `api_user`。若自建站点仍使用旧接口，可把账号的 `provider` 设为 `anyrouter_legacy`，或通过 `PROVIDERS` 把 `check_in_mode` 设为 `legacy`。

#### 旧版 provider 获取 Cookies：

1. 打开浏览器，访问对应站点并登录
2. 打开开发者工具 (F12)
3. 切换到 "Application" 或 "存储" 选项卡
4. 找到 "Cookies" 选项，复制 `session`

![获取 cookies](./assets/request-session.png)

#### 旧版 provider 获取 API User：

通过 F12 工具切到 Network 面板，过滤 Fetch/XHR，找到带 `New-Api-User` 的请求；该值通常是 5 位数。

![获取 api_user](./assets/request-api-user.png)

> [在线 Secrets 配置生成器](https://millylee.github.io/anyrouter-check-in/) 生成的主要是旧版 cookie 配置；新版 AnyRouter 请直接填写 `username`/`email` 与 `password`。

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
    "username": "your_username",
    "password": "your_password"
  },
  {
    "name": "备用账号",
    "provider": "agentrouter",
    "email": "account2@example.com",
    "password": "account2_password"
  },
  {
    "name": "旧版站点账号",
    "provider": "anyrouter_legacy",
    "cookies": {"session": "your_session"},
    "api_user": "12345"
  }
]
```

**字段说明**：

- `username` 或 `email` + `password`：新版 AnyRouter 推荐方式；浏览器登录后自动获取 Bearer，不需要 `api_user`
- `cookies` + `api_user`：仅用于 AgentRouter、旧版站点或显式 `legacy` provider
- `provider` (可选)：指定使用的服务商，默认为 `anyrouter`（新版 NewAPI）
- `name` (可选)：自定义账号显示名称，用于通知和日志中标识账号

**默认值说明**：

- 如果未提供 `provider` 字段，默认使用新版 `anyrouter`
- 如果未提供 `name` 字段，会使用 `Account 1`、`Account 2` 等默认名称
- `anyrouter`、`anyrouter_legacy` 与 `agentrouter` 配置已内置，无需填写
- 默认 `anyrouter` 的旧 `session` Cookie 账号不会静默退回旧接口；会提示改用账号密码或 `anyrouter_legacy`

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

- 脚本每 12 小时执行一次（1. action 无法准确触发，基本延时 1~1.5h；2. 目前观测到 anyrouter 的签到是每 24h 而不是零点就可签到）
- 新版流程先读取服务端 `GET /api/user/checkin` 的 `checked_in_today`；今日已签到则不会重复提交，重复签到响应也按成功处理
- 你也可以随时手动触发签到

## 注意事项

- 新版 AnyRouter 请使用 `username`/`email` + `password`；旧 `session` Cookie 与 `New-Api-User` 已不适用
- AgentRouter、旧版站点或 `anyrouter_legacy` 才需要检查 cookies 和 API User
- 可以在 Actions 页面查看详细的运行日志；日志不会输出密码、Bearer、Cookie 值、代理地址或 Turnstile token
- 支持部分账号失败，只要有账号成功签到，整个任务就不会失败
- `AUTH_UNAUTHORIZED` 通常表示浏览器登录未取得有效 Bearer，或 refresh Cookie 已失效；请重新登录/更新账号密码
- 若站点开启 Turnstile 且 widget 无法完成，脚本会停止并提示，不会发送空 token
- 请求 200，但出现 Error 1040（08004）：Too many connections，官方数据库问题，目前已修复，但遇到几次了，详见 [#7](https://github.com/millylee/anyrouter-check-in/issues/7)

## 配置示例

### 基础配置（新版 AnyRouter）

不指定 provider 时默认使用新版 `anyrouter`，只需用户名/邮箱和密码：

```json
[
  {
    "username": "account1",
    "password": "account1_password"
  },
  {
    "email": "account2@example.com",
    "password": "account2_password"
  }
]
```

### 多服务商与旧版配置

新版 AnyRouter 使用账号密码；AgentRouter 自动签到、旧版站点继续使用 cookies + `api_user`：

```json
[
  {
    "name": "AnyRouter 主账号",
    "provider": "anyrouter",
    "username": "account1",
    "password": "account1_password"
  },
  {
    "name": "AgentRouter 备用",
    "provider": "agentrouter",
    "cookies": {
      "session": "xyz789session"
    },
    "api_user": "user456"
  },
  {
    "name": "旧版站点账号",
    "provider": "anyrouter_legacy",
    "cookies": {
      "session": "abc123session"
    },
    "api_user": "user123"
  }
]
```

## 自定义 Provider 配置（可选）

默认内置 `anyrouter`（新版 NewAPI）、`anyrouter_legacy`（旧 `/api/user/sign_in`）与 `agentrouter`（自动签到）。部分覆盖同名 provider 时，未提供的字段会继承内置配置。

### 基础配置（仅域名）

大多数情况下，只需提供 `domain` 即可，其他路径会自动使用默认值：

```json
{
  "customrouter": {
    "domain": "https://custom.example.com"
  }
}
```

全新的自定义 provider 默认走 `legacy`；若站点是新版 NewAPI，请显式指定 `check_in_mode: "newapi"` 与签到路径：

```json
{
  "customrouter": {
    "domain": "https://custom.example.com",
    "login_path": "/sign-in",
    "login_paths": ["/sign-in", "/login"],
    "check_in_mode": "newapi",
    "status_path": "/api/status",
    "refresh_path": "/api/user/auth/refresh",
    "checkin_path": "/api/user/checkin",
    "checkin_status_path": "/api/user/checkin",
    "checkin_page_paths": ["/wallet", "/profile"],
    "ui_checkin_enabled": true,
    "bypass_method": "waf_cookies",
    "waf_cookie_names": ["acw_tc", "cdn_sec_tc", "acw_sc__v2"]
  }
}
```

**关于 `bypass_method`**：

- 不设置或设置为 `null`：直接使用用户提供的 cookies 进行请求（适合无 WAF 保护的网站）
- 设置为 `"waf_cookies"`：使用 CloakBrowser 打开浏览器获取 WAF cookies；新版 NewAPI 请求会复用同一浏览器上下文

### 在 GitHub Actions 中配置

1. 进入你的仓库 Settings -> Environments -> production
2. 添加新的 secret：
   - Name: `PROVIDERS`
   - Value: 你的 provider 配置（JSON 格式）

**字段说明**：

- `domain` (必需)：服务商的绝对 http(s) origin；不可包含 userinfo、query 或路径，默认端口与主机会规范化
- `login_path` / `login_paths` (可选)：WAF 预热路径与浏览器登录候选路径，默认 `/login`；所有路径必须是同源相对路径
- `login_api_path` (可选)：新版登录响应监听路径，默认 `/api/user/login`
- `check_in_mode` (可选)：`legacy`（旧 cookie 流程）、`newapi`（Bearer + `/api/user/checkin`）、`automatic`（查询用户信息自动签到）；显式设置时优先于 `sign_in_path`
- `sign_in_path` (可选)：**仅 `legacy` 使用**的旧签到 POST 路径，默认 `/api/user/sign_in`；未显式设置 `check_in_mode` 时，`null` 兼容旧配置的自动签到语义
- `checkin_path` / `checkin_status_path` (可选)：新版 GET 状态与 POST 签到路径，内置 `anyrouter` 均为 `/api/user/checkin`
- `status_path` / `refresh_path` (可选)：`/api/status` 与 `/api/user/auth/refresh`，用于读取 Turnstile 状态和轮换短期 Bearer
- `checkin_page_paths` / `ui_checkin_enabled` (可选)：Turnstile 或定制前端下，依次尝试钱包/个人资料页按钮；API 状态仍是事实来源
- `user_info_path` (可选)：用户信息 API 路径，默认为 `/api/user/self`
- `api_user_key` (可选)：**仅 `legacy` 使用**的用户 ID 请求头，默认为 `new-api-user`
- `quota_per_unit` (可选)：额度显示换算单位，默认 `500000`；`/api/status` 返回值优先
- `bypass_method` / `waf_cookie_names` (可选)：WAF 绕过方法与所需 cookie 名称列表

**内置配置说明**：

- `anyrouter`：
  - `check_in_mode: "newapi"`，`login_paths: ["/sign-in", "/login"]`
  - `checkin_path: "/api/user/checkin"`，Bearer 认证，钱包页优先、个人资料页兜底
  - `bypass_method: "waf_cookies"`，`persist_profile: true`
- `anyrouter_legacy`：
  - `check_in_mode: "legacy"`，`sign_in_path: "/api/user/sign_in"` + `new-api-user`
- `agentrouter`：
  - `sign_in_path: null`，`check_in_mode: "automatic"`（查询用户信息时自动签到）
  - `bypass_method: "waf_cookies"`，`use_proxy: true`

**重要提示**：

- `PROVIDERS` 是可选的，不配置则使用三个内置 provider
- 自定义的 provider 配置会覆盖同名默认配置；同名 override 可以省略 `domain`，其他未提供的字段继续继承
- 显式 `null` 对可选路径表示清空，对 `check_in_mode` / `quota_per_unit` 等标量表示继承默认值
- 若旧版站点仍用 `anyrouter` 名称，请在账号中改用 `provider: "anyrouter_legacy"`，或显式覆盖 `check_in_mode: "legacy"`

## 代理配置（可选）

内置的 `agentrouter` 默认 `use_proxy: true`。如果你的运行环境访问该平台不稳定，可以在 GitHub Actions 中配置 mihomo 订阅代理。

在仓库 Settings -> Environments -> production -> Environment secrets 中添加：

- `PROXY_SUBSCRIPTION_URL`：Clash/Mihomo 订阅链接。设置后，workflow 会运行 `scripts/setup_mihomo_proxy.sh`，启动本地代理并写入 `CHECKIN_PROXY_URL`。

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

1. 新版 AnyRouter 是否使用了 `username`/`email` + `password`，而不是旧 `session` Cookie
2. AgentRouter / `anyrouter_legacy` 的 cookies 和 API User 是否仍有效
3. 浏览器登录是否被 Turnstile、2FA、密码加密或登录 challenge 拦截
4. `/api/status` 是否显示 `checkin_enabled: true`，以及 `turnstile_check` 是否开启
5. 自建站点是否应改用 `check_in_mode: "legacy"` 或 `checkin_path` 等新版字段
6. 查看 Actions 运行日志获取详细错误信息（敏感值已脱敏）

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
# ANYROUTER_ACCOUNTS=[{"name":"账号1","username":"your_username","password":"your_password"}]
# PROVIDERS={"agentrouter":{"domain":"https://agentrouter.org"}}
# PROXY_SUBSCRIPTION_URL=https://example.com/sub?token=xxx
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
