# renew.py - DigitalPlat API 查询 + 浏览器点续期版
#
# 流程（2026-12-14 定）：
#   1. API Key 只查询：拉域名列表和到期日，判断哪些进入续期窗口。
#      API 续期接口对免费子域名返回 registered_domain_not_found，
#      实测 18 次运行续期成功 0 次，所以不再用 API 续期。
#   2. 进入窗口的域名，用账号密码登录 Dashboard 点 Renew / Free Renewal。
#   3. 登录后保存 Cookie（storage_state），下次先用 Cookie 免登录；
#      Cookie 失效才重新用密码登录，登录成功后覆盖保存新 Cookie。
#   4. 点完后用 API 重新查询到期日核对，变了才算续期成功。
# 把结构化结果写到 renew_result.json。
#
# 本脚本不发任何通知、不做任何消息样式：
#   - 没有 Telegram / 微信代码，没有 TG_BOT_TOKEN / WX_PUSH_URL 等环境变量
#   - 没有 emoji、没有 Markdown、没有 HTML，返回的只是纯数据
#   - 通知文案（TG 用 HTML、微信用纯文本）全部在
#     .github/workflows/renew.yml 的 "Send notification" 步骤里，
#     以后想改推送样式只改工作流文件，不用动这个脚本。

import json
import logging
import os
import sys
from datetime import datetime

import requests

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

# --- 1. 从环境变量中读取配置 ---
DP_API_KEYS_RAW = os.getenv("DP_API_KEY", "")
DP_API_KEYS = [k.strip() for k in DP_API_KEYS_RAW.split(",") if k.strip()]

DP_ACCOUNT_EMAILS_RAW = os.getenv("DP_ACCOUNT_EMAILS", "")
DP_ACCOUNT_EMAILS = [e.strip() for e in DP_ACCOUNT_EMAILS_RAW.split(",") if e.strip()]


def _parse_passwords(raw):
    """密码与邮箱按索引对齐。支持 JSON 数组，或每行一个密码
    （密码可能含逗号，所以不用逗号分隔）。"""
    raw = (raw or "").strip()
    if not raw:
        return []
    if raw.startswith("["):
        try:
            return [str(p) for p in json.loads(raw)]
        except Exception:
            return []
    return [line.strip() for line in raw.splitlines() if line.strip()]


DP_ACCOUNT_PASSWORDS = _parse_passwords(os.getenv("DP_ACCOUNT_PASSWORDS", ""))

# Cookie 保存目录（工作流用 actions/cache 缓存这个目录跨运行复用）。
COOKIE_DIR = os.getenv("DP_COOKIE_DIR", ".cookies")

# 没到期的账号也访问一次 Dashboard 刷新 Cookie（每周保活运行时打开）。
COOKIE_KEEPALIVE = os.getenv("DP_COOKIE_KEEPALIVE", "") == "1"

# 结构化结果的输出路径，工作流的通知步骤会读这个文件。
# 本地测试可改成别的路径；工作流里不设此变量时默认就是 renew_result.json。
RESULT_PATH = os.getenv("RENEW_RESULT_PATH", "renew_result.json")

API_BASE_URL = "https://domain-api.digitalplat.org/api/v1"

# Dashboard 续期窗口是到期前 180 天，剩余 <=180 天就点续期。
RENEW_WITHIN_DAYS = 180

DASHBOARD_BASE = "https://dashboard.digitalplat.org"


def get_headers(api_key):
    """构建官方 API 请求头"""
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def parse_expiry_days(expiry_str):
    """解析到期时间字符串并计算剩余天数，解析失败返回 None"""
    if not expiry_str:
        return None
    expiry_str = str(expiry_str).strip()

    formats = [
        "%Y%m%d",
        "%Y-%m-%d",
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%SZ",
    ]

    clean_str = expiry_str.split(".")[0].rstrip("Z")
    for fmt in formats:
        try:
            exp_dt = datetime.strptime(clean_str, fmt)
            return (exp_dt - datetime.now()).days
        except ValueError:
            continue
    return None


def fetch_domains(api_key):
    """通过 API 获取域名列表，返回 (domains, error)"""
    url = f"{API_BASE_URL}/domains"
    try:
        response = requests.get(url, headers=get_headers(api_key), timeout=30)
        if response.status_code != 200:
            return None, f"获取域名列表失败，状态码: {response.status_code}, 响应: {response.text}"

        data = response.json()
        domains = data.get("data", [])
        if isinstance(domains, dict):
            domains = domains.get("domains", [])
        return domains, None
    except Exception as e:
        return None, f"获取域名列表异常: {str(e)}"


def _cookie_path(index):
    return os.path.join(COOKIE_DIR, f"account_{index}.json")


def _find_button(page, texts):
    """在主页面和所有 iframe 里按文字找按钮，返回 locator 或 None。"""
    for frame in [page] + list(page.frames):
        for text in texts:
            try:
                loc = frame.locator(f"button:has-text('{text}')").first
                if loc.count() > 0 and loc.is_visible():
                    return loc
            except Exception:
                continue
    return None


def _wait_turnstile(page, timeout_s=30):
    """等 Turnstile 验证通过；有复选框就点一下，没有就直接返回 True。"""
    import time

    deadline = time.time() + timeout_s
    clicked = False
    while time.time() < deadline:
        try:
            token = page.evaluate(
                "() => { const el = document.querySelector("
                "'input[name=\"cf-turnstile-response\"],"
                "input[name=\"g-recaptcha-response\"]');"
                " return el ? el.value : null; }"
            )
        except Exception:
            token = None
        if token:
            return True
        if token is None:
            return True  # 页面没有 Turnstile
        if not clicked:
            for frame in page.frames:
                if "challenges.cloudflare.com" in (frame.url or ""):
                    try:
                        frame.locator("body").click(position={"x": 30, "y": 25}, timeout=3000)
                        clicked = True
                    except Exception:
                        pass
                    break
        page.wait_for_timeout(1000)
    return False


def _page_debug(page, label):
    try:
        text = page.evaluate("() => document.body ? document.body.innerText : ''")
    except Exception:
        text = ""
    text = " ".join(str(text).split())[:300]
    logger.info(f"[debug] {label} url={page.url} title={page.title()} text={text}")


def _is_logged_in(page):
    if "login" in (page.url or "").lower():
        return False
    try:
        if page.locator("input[type='password']").count() > 0:
            return False
        text = page.evaluate("() => document.body ? document.body.innerText : ''")
    except Exception:
        return False
    markers = ["退出登录", "Logout", "My Domains", "我的域名", "API Keys", "域名列表"]
    return any(m in str(text) for m in markers)


def _browser_login(page, email, password):
    """邮箱密码登录 Dashboard，成功返回 True。"""
    page.goto(f"{DASHBOARD_BASE}/auth/login", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    accept = _find_button(page, ["Accept all"])
    if accept:
        try:
            accept.click(timeout=3000)
            page.wait_for_timeout(1000)
        except Exception:
            pass
    email_input = page.locator(
        "input[name='email'], input[type='email'], "
        "input[placeholder='you@example.com']"
    ).first
    email_input.fill(email, timeout=15000)
    next_btn = _find_button(page, ["Next"])
    if next_btn:
        next_btn.click(timeout=5000)
        page.wait_for_timeout(3000)
    pwd_input = page.locator(
        "input[name='password'], input[type='password']"
    ).first
    pwd_input.fill(password, timeout=15000)
    page.wait_for_timeout(2000)
    if not _wait_turnstile(page):
        logger.warning("Turnstile 验证未通过，登录中止")
        return False
    login_btn = _find_button(page, ["登录", "Login", "Sign in"])
    if login_btn:
        login_btn.click(timeout=5000)
    else:
        pwd_input.press("Enter")
    page.wait_for_timeout(6000)
    return _is_logged_in(page)


def _browser_renew_one(page, domain):
    """在域名管理页点 Renew -> Free Renewal，返回 (ok, detail)。"""
    page.goto(
        f"{DASHBOARD_BASE}/panel/main?page=%2Fpanel%2Fmanager%2F{domain}",
        wait_until="domcontentloaded",
        timeout=60000,
    )
    page.wait_for_timeout(5000)
    _page_debug(page, f"域名页 {domain}")
    renew_btn = _find_button(page, ["Renew", "续期", "续费"])
    if not renew_btn:
        return False, "未找到 Renew 按钮"
    renew_btn.click(timeout=5000)
    page.wait_for_timeout(4000)
    free_btn = _find_button(page, ["Free Renewal", "免费续期", "免费续费"])
    if not free_btn:
        return False, "未找到 Free Renewal 按钮"
    free_btn.click(timeout=5000)
    page.wait_for_timeout(5000)
    confirm = _find_button(page, ["Confirm", "Yes", "OK"])
    if confirm:
        try:
            confirm.click(timeout=3000)
            page.wait_for_timeout(3000)
        except Exception:
            pass
    return True, "已点击 Free Renewal"


def browser_renew_account(email, password, index, due_domains):
    """用 Cookie（优先）或账号密码登录，逐个点续期。

    返回 {domain: (clicked_ok, detail)}；clicked_ok 只代表按钮点完，
    是否真续上由调用方用 API 复查到期日决定。
    due_domains 为空且 COOKIE_KEEPALIVE 时只刷新 Cookie。
    """
    from playwright.sync_api import sync_playwright

    results = {}
    cookie_path = _cookie_path(index)
    os.makedirs(COOKIE_DIR, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context_kwargs = {}
        if os.path.exists(cookie_path):
            context_kwargs["storage_state"] = cookie_path
            logger.info(f"账号 {index} 使用已保存 Cookie 尝试免登录")
        context = browser.new_context(**context_kwargs)
        page = context.new_page()
        try:
            logged_in = False
            if os.path.exists(cookie_path):
                page.goto(f"{DASHBOARD_BASE}/dashboard", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4000)
                _page_debug(page, f"账号{index} Cookie检查")
                logged_in = _is_logged_in(page)
            if not logged_in:
                if not password:
                    for d in due_domains:
                        results[d] = (False, "Cookie 已失效且未配置 DP_ACCOUNT_PASSWORDS")
                    return results
                logger.info(f"账号 {index} Cookie 无效，改用账号密码登录")
                if not _browser_login(page, email, password):
                    for d in due_domains:
                        results[d] = (False, "账号密码登录失败（可能卡 Turnstile 验证）")
                    return results
                logger.info(f"账号 {index} 登录成功")
                _page_debug(page, f"账号{index} 登录后")
            else:
                logger.info(f"账号 {index} Cookie 有效，免登录")
            # 保存 / 刷新 Cookie，下次免登录
            context.storage_state(path=cookie_path)
            for domain in due_domains:
                try:
                    results[domain] = _browser_renew_one(page, domain)
                except Exception as e:
                    results[domain] = (False, f"浏览器续期异常: {str(e)[:100]}")
                # 每续一个就刷新一次 Cookie，防止中途轮换丢失
                try:
                    context.storage_state(path=cookie_path)
                except Exception:
                    pass
            return results
        finally:
            context.close()
            browser.close()


def process_account(api_key, email, index, password=None):
    """处理单个账号下的域名检查与续期，返回结构化 dict（不含任何样式）"""
    account_label = f"{index}. {email}"
    logger.info(f"开始处理账号: {account_label}")

    # 严格校验当前账号是否有对应的 API Key
    if not api_key:
        logger.warning(f"账号 {account_label} 未配置对应的 DP_API_KEY，已跳过。")
        return {
            "index": index,
            "email": email,
            "status": "no_key",
            "error": "未配置对应的 API 密钥 (DP_API_KEY)",
            "domains": [],
        }

    domains, err = fetch_domains(api_key)
    if err:
        logger.error(f"账号 {account_label} 出错: {err}")
        return {
            "index": index,
            "email": email,
            "status": "error",
            "error": err,
            "domains": [],
        }

    if not domains:
        logger.info(f"账号 {account_label} 未找到任何域名或获取列表为空。")
        return {
            "index": index,
            "email": email,
            "status": "empty",
            "error": None,
            "domains": [],
        }

    domain_results = []
    due = []  # (entry, name, expiry_raw)
    for d in domains:
        name = d.get("name") or d.get("domain")
        if not name:
            continue
        expiry_raw = d.get("expires_at") or d.get("expiry_date") or d.get("expire_at") or d.get("expires")
        remaining_days = parse_expiry_days(expiry_raw)
        logger.info(f"检查域名: {name} (到期时间: {expiry_raw}, 剩余天数: {remaining_days})")
        entry = {
            "name": name,
            "expiry": str(expiry_raw) if expiry_raw is not None else None,
            "remaining_days": remaining_days,
            "result": "skipped",
            "detail": "未到期",
        }
        domain_results.append(entry)
        if remaining_days is None or remaining_days <= RENEW_WITHIN_DAYS:
            due.append((entry, name, expiry_raw))

    if due:
        logger.info(
            f"账号 {index} 有 {len(due)} 个域名进入 {RENEW_WITHIN_DAYS} 天续期窗口: "
            + ", ".join(name for _, name, _ in due)
        )
        try:
            clicked = browser_renew_account(
                email, password, index, [name for _, name, _ in due]
            )
        except Exception as e:
            clicked = {name: (False, f"浏览器启动失败: {str(e)[:100]}") for _, name, _ in due}
        # 用 API 复查到期日，变了才算真续上
        after, _err = fetch_domains(api_key)
        after_map = {}
        for d in after or []:
            n = d.get("name") or d.get("domain")
            if n:
                after_map[n] = d.get("expires_at") or d.get("expiry_date") or d.get("expire_at")
        for entry, name, expiry_raw in due:
            ok, detail = clicked.get(name, (False, "未执行"))
            new_expiry = after_map.get(name)
            if ok and new_expiry and str(new_expiry) != str(expiry_raw):
                entry["result"] = "renewed"
                entry["detail"] = f"+1年（新到期 {new_expiry}）"
                entry["expiry"] = str(new_expiry)
                logger.info(f"域名 {name} 续期成功，新到期 {new_expiry}")
            elif ok:
                entry["result"] = "failed"
                entry["detail"] = "已点 Free Renewal 但到期日未变化，请人工核查"
                logger.warning(f"域名 {name} 已点击但到期日未变化")
            else:
                entry["result"] = "failed"
                entry["detail"] = detail
                logger.warning(f"域名 {name} 续期失败: {detail}")
    elif COOKIE_KEEPALIVE and os.path.exists(_cookie_path(index)):
        # 每周保活：没到期也访问一次 Dashboard 刷新 Cookie
        try:
            browser_renew_account(email, password, index, [])
            logger.info(f"账号 {index} Cookie 已刷新")
        except Exception as e:
            logger.warning(f"账号 {index} Cookie 刷新失败: {str(e)[:100]}")

    return {
        "index": index,
        "email": email,
        "status": "ok",
        "error": None,
        "domains": domain_results,
    }


def write_result(result):
    """把结构化结果写文件，供工作流的通知步骤读取"""
    with open(RESULT_PATH, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    logger.info(f"结果已写入 {RESULT_PATH}")


def main():
    try:
        if not DP_API_KEYS:
            raise ValueError("缺少必需的环境变量 DP_API_KEY，请在 GitHub Secrets 中配置。")

        account_emails = DP_ACCOUNT_EMAILS
        if not account_emails:
            account_emails = [f"account_{i+1}@digitalplat.org" for i in range(len(DP_API_KEYS))]

        accounts = []
        for idx, email in enumerate(account_emails, 1):
            # 严格按照索引匹配：第 1 个邮箱配第 1 个 Key，第 2 个邮箱配第 2 个 Key
            key_index = idx - 1
            current_api_key = DP_API_KEYS[key_index] if key_index < len(DP_API_KEYS) else None
            current_password = (
                DP_ACCOUNT_PASSWORDS[key_index]
                if key_index < len(DP_ACCOUNT_PASSWORDS) else None
            )
            accounts.append(process_account(current_api_key, email, idx, current_password))

        summary = {
            "accounts": len(accounts),
            "domains": sum(len(a["domains"]) for a in accounts),
            "renewed": sum(1 for a in accounts for d in a["domains"] if d["result"] == "renewed"),
            "skipped": sum(1 for a in accounts for d in a["domains"] if d["result"] == "skipped"),
            "failed": sum(1 for a in accounts for d in a["domains"] if d["result"] == "failed"),
        }
        status = "ok" if summary["failed"] == 0 else "partial"

        result = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "status": status,
            "summary": summary,
            "accounts": accounts,
        }
        write_result(result)
        logger.info(
            "所有账号任务执行完毕：共 %d 个账号 / %d 个域名，续期成功 %d，跳过 %d，失败 %d。",
            summary["accounts"], summary["domains"],
            summary["renewed"], summary["skipped"], summary["failed"],
        )

    except Exception as e:
        error_msg = f"脚本运行发生严重错误: {str(e)}"
        logger.error(error_msg)
        # 致命错误也要写一份结构化结果，让工作流的通知步骤（if: always()）
        # 能照常发一条报错通知，而不是静默失败。
        write_result({
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "status": "error",
            "summary": {"accounts": 0, "domains": 0, "renewed": 0, "skipped": 0, "failed": 0},
            "accounts": [],
            "error": error_msg,
        })
        sys.exit(1)


if __name__ == "__main__":
    main()
