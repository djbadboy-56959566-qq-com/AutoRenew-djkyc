#!/usr/bin/env python3
"""DigitalPlat Cookie 保活 + 面板接口续期（跑在 Serv00 s13，纯标准库）。

流程（用户 2026-12-14 定案）：
  GitHub 工作流每周定时 -> SSH 到 s13 -> 跑本脚本
  API Key 查到期（domain-api，不走 CF）
  -> 到期（<=120 天，Dashboard 实测窗口）的账号用保存的 Cookie 调面板接口续期
  -> 没到期的也访问一次面板刷新 Cookie 保活（Set-Cookie 轮换写回）
  -> API 复查到期日，变了才算续成功
  -> 结果写 renew_result.json，工作流读回发 TG/微信通知

Cookie 文件：~/.dp_cookies/account<N>.txt，一行 Cookie 头字符串，权限 600。
初始 Cookie 由用户手动登录 Dashboard 后导出填入；失效时通知重新导出。
配置走环境变量：DP_API_KEY / DP_ACCOUNT_EMAILS（逗号分隔，顺序对齐）。
"""
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API_BASE = "https://domain-api.digitalplat.org/api/v1"
PANEL_BASE = "https://dashboard.digitalplat.org/_panel_api"
COOKIE_DIR = os.path.expanduser(os.getenv("DP_COOKIE_DIR", "~/.dp_cookies"))
RENEW_WITHIN_DAYS = int(os.getenv("DP_RENEW_WITHIN_DAYS", "120"))
RESULT_PATH = os.getenv("DP_RESULT_PATH", "renew_result.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def split_env(name):
    raw = os.getenv(name, "")
    return [p.strip() for p in raw.replace("\n", ",").split(",") if p.strip()]


def parse_days(expiry):
    if not expiry:
        return None
    s = str(expiry).strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y/%m/%d"):
        try:
            d = datetime.strptime(s[:len(datetime.now().strftime(fmt))], fmt)
            return (d.date() - datetime.now(timezone.utc).date()).days
        except ValueError:
            continue
    return None


def api_domains(api_key):
    req = urllib.request.Request(
        f"{API_BASE}/domains",
        headers={"Authorization": f"Bearer {api_key}", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
        return data.get("data") or [], None
    except Exception as e:
        return [], f"API 查询失败: {str(e)[:120]}"


class Panel:
    """带 Cookie jar 的面板接口客户端，自动保存轮换后的 Cookie。"""

    def __init__(self, index):
        self.index = index
        self.path = os.path.join(COOKIE_DIR, f"account{index}.txt")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = None
        self.loaded = False
        if os.path.exists(self.path):
            header = open(self.path).read().strip()
            for part in header.split(";"):
                if "=" in part:
                    name, value = part.split("=", 1)
                    self.jar.set_cookie(http.cookiejar.Cookie(
                        version=0, name=name.strip(), value=value.strip(),
                        port=None, port_specified=False,
                        domain="dashboard.digitalplat.org",
                        domain_specified=True, domain_initial_dot=False,
                        path="/", path_specified=True, secure=True,
                        expires=None, discard=True, comment=None,
                        comment_url=None, rest={}))
            self.loaded = bool(header)

    def save(self):
        os.makedirs(COOKIE_DIR, exist_ok=True)
        header = "; ".join(f"{c.name}={c.value}" for c in self.jar)
        if header:
            with open(self.path, "w") as f:
                f.write(header + "\n")
            os.chmod(self.path, 0o600)

    def request(self, method, path, body=None):
        url = PANEL_BASE + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("User-Agent", UA)
        req.add_header("Accept", "application/json")
        if data:
            req.add_header("Content-Type", "application/json")
        if self.csrf and method != "GET":
            req.add_header("X-CSRF-Token", self.csrf)
        try:
            with self.opener.open(req, timeout=30) as r:
                text = r.read().decode(errors="replace")
                return r.status, text
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors="replace")
        except Exception as e:
            return 0, str(e)[:200]

    def refresh_csrf(self):
        status, text = self.request("GET", "/api/security/csrf")
        if status == 200:
            try:
                self.csrf = json.loads(text).get("csrf_token")
            except Exception:
                pass
        return status

    def keepalive(self):
        """访问面板刷新 Cookie；返回 (ok, detail)。"""
        if not self.loaded:
            return False, "未配置 Cookie，请手动登录导出"
        self.refresh_csrf()
        status, text = self.request("GET", "/api/auth/me")
        self.save()
        if status == 200:
            return True, "Cookie 有效已刷新"
        return False, f"Cookie 已失效（HTTP {status}），请重新登录导出"

    def renew(self, domain):
        self.refresh_csrf()
        status, text = self.request(
            "POST",
            f"/api/domains/{urllib.parse.quote(domain, safe='')}/renew",
            {"renewal_type": "free", "years": 1})
        self.save()
        return status, text[:300]


def process_account(api_key, email, index):
    domains, err = api_domains(api_key)
    if err:
        return {"index": index, "email": email, "status": "error",
                "error": err, "domains": []}
    entries, due = [], []
    for d in domains:
        name = d.get("domain") or d.get("name")
        if not name:
            continue
        expiry = d.get("expires_at") or d.get("expiry_date")
        days = parse_days(expiry)
        entry = {"name": name, "expiry": str(expiry) if expiry else None,
                 "remaining_days": days, "result": "skipped", "detail": "未到期"}
        entries.append(entry)
        log(f"检查域名: {name} 到期 {expiry} 剩 {days} 天")
        if days is None or days <= RENEW_WITHIN_DAYS:
            due.append((entry, name, expiry))

    panel = Panel(index)
    ok, detail = panel.keepalive()
    log(f"账号 {index} {detail}")
    if due and not ok:
        for entry, name, _ in due:
            entry["result"] = "failed"
            entry["detail"] = detail
    elif due:
        for entry, name, expiry in due:
            status, text = panel.renew(name)
            log(f"续期 {name}: HTTP {status} {text[:120]}")
            after, _ = api_domains(api_key)
            new_expiry = next(
                (d.get("expires_at") for d in after
                 if (d.get("domain") or d.get("name")) == name), None)
            if new_expiry and str(new_expiry) != str(expiry):
                entry["result"] = "renewed"
                entry["detail"] = f"+1年（新到期 {new_expiry}）"
                entry["expiry"] = str(new_expiry)
            else:
                entry["result"] = "failed"
                entry["detail"] = f"面板续期 HTTP {status}，到期日未变化: {text[:100]}"
    return {"index": index, "email": email, "status": "ok",
            "error": None, "cookie": detail, "domains": entries}


def main():
    keys, emails = split_env("DP_API_KEY"), split_env("DP_ACCOUNT_EMAILS")
    accounts = []
    for i, email in enumerate(emails, 1):
        key = keys[i - 1] if i - 1 < len(keys) else None
        if not key:
            accounts.append({"index": i, "email": email, "status": "error",
                             "error": "未配置对应 API Key", "domains": []})
            continue
        accounts.append(process_account(key, email, i))
    total = sum(len(a["domains"]) for a in accounts)
    renewed = sum(1 for a in accounts for d in a["domains"] if d["result"] == "renewed")
    skipped = sum(1 for a in accounts for d in a["domains"] if d["result"] == "skipped")
    failed = sum(1 for a in accounts for d in a["domains"] if d["result"] == "failed")
    result = {"generated_at": datetime.now(timezone.utc).isoformat(),
              "accounts": accounts,
              "summary": {"accounts": len(accounts), "domains": total,
                          "renewed": renewed, "skipped": skipped, "failed": failed}}
    with open(RESULT_PATH, "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    log(f"完成：{len(accounts)} 账号 / {total} 域名，续期成功 {renewed}，跳过 {skipped}，失败 {failed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
