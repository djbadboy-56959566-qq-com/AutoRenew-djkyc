# 商汤小浣熊每日登录领 300 积分

多账号自动登录商汤小浣熊，触发并核对每日 300 积分。先单账号实测，确认
`daily_grant` 到账机制后再加多账号。

## 机制（2026-12-13 查实 / 待实测）

- 密码登录直连 API：`POST https://xiaohuanxiong.com/api/iam/v1/auth/login/password/phone`，
  字段 `nation_code`、`phone`、`password`、`product_codes:["work"]`；
  手机号/密码经前端 `encryptCredential` 加密（AES-CFB、NoPadding、随机 IV 前置、Base64），
  密钥为官网登录页 config 的 `publicKey`，脚本每次动态提取，不硬编码。
  假账号实测返回 HTTP 401 `AUTH_ACCOUNT_OR_PASSWORD_INVALID`，非验证码拦截。
- 每日 300 领取机制未实测确认：脚本登录后查余额/流水 → 心跳
  `POST /api/web/auth/v1/devices_current_heartbeat` → `GET /api/web/office/v3/setting_info`
  → 再查余额/流水，对比今日 `daily_grant` 是否到账。
  出现验证码/风控立即停该账号并在通知里报出，不绕、不重试刷。
- 首登礼包（桌面/移动各 3000）默认不领；确需时设
  `XIAOHUANXIONG_ONBOARDING_GRANT=1` 手动开。

## 配置

仓库 **Settings → Secrets and variables → Actions** 新增：

- `XIAOHUANXIONG_ACCOUNTS`（JSON 列表，先放一个账号实测）：

```json
[{"name":"djbadboy","phone":"13800000000","password":"你的密码"}]
```

推送复用仓库已有共享变量 `TG_BOT_TOKEN` / `TG_CHAT_ID` /
`WX_PUSH_URL` / `WX_PUSH_TOKEN`，不用重复配。

## 运行

- 定时：每天北京时间 08:17（cron `17 0 * * *` UTC）。
- 手动：Actions → 「小浣熊 每日登录领 300 积分」→ Run workflow。
  首次请先加好 Secret 再手动触发一次单账号实测，看通知里是
  「今日300已到账」还是「未确认」。
- 本地检查（不登录）：`python3 Xiaohuanxiong/xiaohuanxiong_daily.py --check-config`

脚本只写 `Xiaohuanxiong/xiaohuanxiong_result.json`，通知样式
（TG HTML + 微信纯文本，带官网链接）全部在
`.github/workflows/xiaohuanxiong-daily.yml` 的 Send notification 步骤里。

官网：https://xiaohuanxiong.com/
