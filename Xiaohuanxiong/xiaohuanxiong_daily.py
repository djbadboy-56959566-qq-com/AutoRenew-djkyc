#!/usr/bin/env python3
"""
商汤小浣熊每天自动登录领每日 300 积分 — 多账号（先单账号实测）

已查实（2026-12-13）:
  密码登录直连 API:
    POST https://xiaohuanxiong.com/api/iam/v1/auth/login/password/phone
    {"nation_code":"+86","phone":"<加密>","password":"<加密>",
     "product_codes":["work"]}
    成功信封 code="OK", data.access_token, data.token_type="Bearer"。
    phone/password 经前端 encryptCredential 加密:
    AES-CFB (CFB128), NoPadding, 随机 16 字节 IV 前置, Base64。
    密钥是官网登录页 config 里的 publicKey（16 字符对称密钥）,
    本脚本每次从 https://xiaohuanxiong.com/login 页面动态提取,
    不硬编码；提取失败直接报错停，不猜。
    密码流程无 verifyCaptcha、无 captcha_token。
    假账号实测返回 HTTP 401 code="AUTH_ACCOUNT_OR_PASSWORD_INVALID",
    不是 CAPTCHA_FAILED。
  每日 300 领取机制未实测确认（证据冲突）:
    第三方记录服务端 00:00 自动发、当日登录/心跳延长 7 天;
    桌面端又有「领取积分」弹窗, 官方称领取可能需安全验证。
    所以本脚本把链路做成可观测的:
    登录 -> 查余额/流水 -> 心跳 -> setting_info -> 再查余额/流水,
    对比判断今日 daily_grant 是否到账。
    出现验证码/风控错误立即停该账号并报出, 不绕、不重试刷。

账号来源（只用环境变量, 不写进代码/仓库）:
  XIAOHUANXIONG_ACCOUNTS='[{"name":"djbadboy","phone":"138...","password":"..."}]'
密码/token 绝不打印、绝不写结果 JSON, 手机号只显示前3+后4。
只用标准库（含纯 Python AES-128 实现, 仅加密方向, 供 CFB 用）。
本脚本不发通知: 只写结构化结果 JSON, 通知样式全部在工作流里。
用法:
  python3 Xiaohuanxiong/xiaohuanxiong_daily.py
  python3 Xiaohuanxiong/xiaohuanxiong_daily.py --check-config
可选开关（默认关, 首登礼包不要误领）:
  XIAOHUANXIONG_ONBOARDING_GRANT=1  # 额外调桌面/移动首登 grant 端点
"""
import base64
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

RESULT_PATH = os.getenv("XIAOHUANXIONG_RESULT_PATH",
                        "Xiaohuanxiong/xiaohuanxiong_result.json")
BASE = "https://xiaohuanxiong.com"
BEIJING = timezone(timedelta(hours=8))
CAPTCHA_HINTS = ("CAPTCHA", "VERIFY", "RISK", "验证码", "风控",
                 "200108", "200109", "TOO_MANY", "RATE_LIMIT")

# ---------------------------------------------------------------- AES-128
# 纯 Python 实现, 只需加密方向 (CFB 加密/解密都只用块加密)。
# S 盒按 GF(2^8) 乘法逆 + 仿射变换现场生成, 避免手抄表出错。

def _gf_mul(a, b):
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _gf_pow(a, e):
    r = 1
    while e:
        if e & 1:
            r = _gf_mul(r, a)
        a = _gf_mul(a, a)
        e >>= 1
    return r


def _make_sbox():
    sbox = []
    for i in range(256):
        inv = 0 if i == 0 else _gf_pow(i, 254)
        s = inv
        for shift in (1, 2, 3, 4):
            s ^= ((inv << shift) | (inv >> (8 - shift))) & 0xFF
        sbox.append((s ^ 0x63) & 0xFF)
    return sbox


_SBOX = _make_sbox()
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]


def _key_expand(key):
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        temp = list(w[i - 1])
        if i % 4 == 0:
            temp = [_SBOX[temp[1]] ^ _RCON[i // 4 - 1],
                    _SBOX[temp[2]], _SBOX[temp[3]], _SBOX[temp[0]]]
        w.append([w[i - 4][j] ^ temp[j] for j in range(4)])
    return w


def aes128_encrypt_block(key, block):
    assert len(key) == 16 and len(block) == 16
    w = _key_expand(key)
    # state 按列优先: state[r][c] = block[r + 4*c]
    s = [[block[r + 4 * c] ^ w[c][r] for c in range(4)] for r in range(4)]
    for rnd in range(1, 11):
        # SubBytes + ShiftRows
        s = [[_SBOX[s[r][(c + r) % 4]] for c in range(4)] for r in range(4)]
        if rnd < 10:  # MixColumns (最后一轮跳过)
            for c in range(4):
                a = [s[r][c] for r in range(4)]
                s[0][c] = _gf_mul(a[0], 2) ^ _gf_mul(a[1], 3) ^ a[2] ^ a[3]
                s[1][c] = a[0] ^ _gf_mul(a[1], 2) ^ _gf_mul(a[2], 3) ^ a[3]
                s[2][c] = a[0] ^ a[1] ^ _gf_mul(a[2], 2) ^ _gf_mul(a[3], 3)
                s[3][c] = _gf_mul(a[0], 3) ^ a[1] ^ a[2] ^ _gf_mul(a[3], 2)
        for c in range(4):  # AddRoundKey
            for r in range(4):
                s[r][c] ^= w[rnd * 4 + c][r]
    return bytes(s[r][c] for c in range(4) for r in range(4))


def aes_cfb128_encrypt(key, iv, data):
    out = bytearray()
    feedback = iv
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        keystream = aes128_encrypt_block(key, feedback)
        cipher = bytes(x ^ y for x, y in zip(chunk, keystream))
        out += cipher
        if len(chunk) == 16:
            feedback = cipher
    return bytes(out)


def encrypt_credential(text, public_key):
    """前端 encryptCredential: AES-CFB/NoPadding, IV 前置, Base64。"""
    key = public_key.encode("utf-8")
    if len(key) != 16:
        raise ValueError(f"publicKey 长度应为16, 实际{len(key)}")
    iv = os.urandom(16)
    cipher = aes_cfb128_encrypt(key, iv, str(text).encode("utf-8"))
    return base64.b64encode(iv + cipher).decode()


def aes_self_test():
    # NIST 已知向量: key=000102..0f, pt=00112233..ff
    key = bytes(range(16))
    pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    ct = aes128_encrypt_block(key, pt).hex()
    assert ct == "69c4e0d86a7b0430d8cdb78070b4c55a", ct
    return True


# ---------------------------------------------------------------- HTTP

def mask(phone):
    p = str(phone or "")
    return p[:3] + "****" + p[-4:] if len(p) >= 7 else "****"


def fetch_public_key():
    """从官网登录页 config 动态提取 publicKey, 不硬编码。"""
    req = urllib.request.Request(BASE + "/login", headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        html = resp.read().decode("utf-8", "replace")
    m = re.search(r'publicKey[^A-Za-z0-9]{1,6}([A-Za-z0-9_-]{8,64})', html)
    if not m:
        raise RuntimeError("登录页未找到 publicKey, 页面结构可能已变, 停")
    return m.group(1)


class Client:
    def __init__(self, phone):
        self.token = None
        # 稳定设备 ID 由手机号哈希派生, 服务端只看到 UUID, 不进日志
        digest = hashlib.sha256(("xiaohuanxiong:" + str(phone)).encode()).digest()
        self.device_id = str(uuid.UUID(bytes=digest[:16], version=4))

    def req(self, method, path, data=None, auth=False):
        body = json.dumps(data).encode() if data is not None else None
        r = urllib.request.Request(BASE + path, data=body, method=method)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
            "Referer": BASE + "/login",
            "Origin": BASE,
            "X-Client-Device-ID": self.device_id,
            "X-Raccoon-Language": "zh-CN",
        }
        if auth and self.token:
            headers["Authorization"] = "Bearer " + self.token
        for k, v in headers.items():
            r.add_header(k, v)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"code": str(e.code), "message": raw[:200]}

    def login(self, phone, password, public_key):
        nation, number = "+86", str(phone).strip()
        if number.startswith("+"):
            m = re.match(r"(\+\d{1,4})(\d+)$", number)
            if m:
                nation, number = m.group(1), m.group(2)
        elif number.startswith("86") and len(number) == 13:
            number = number[2:]
        status, res = self.req("POST", "/api/iam/v1/auth/login/password/phone", {
            "nation_code": nation,
            "phone": encrypt_credential(number, public_key),
            "password": encrypt_credential(password, public_key),
            "product_codes": ["work"],
        })
        data = res.get("data") or {}
        token = data.get("access_token") or data.get("accessToken") or ""
        if res.get("code") == "OK" and token:
            self.token = token
            return True, status, res
        return False, status, res


def err_text(status, res):
    code = res.get("code") if isinstance(res, dict) else ""
    msg = (res.get("message") or res.get("msg") or "") if isinstance(res, dict) else ""
    return f"HTTP {status} code={code} message={str(msg)[:120]}"


def is_captcha_block(status, res):
    txt = json.dumps(res, ensure_ascii=False).upper() if isinstance(res, dict) else ""
    return any(h in txt for h in CAPTCHA_HINTS)


def find_balance(obj):
    """从余额信封里递归找最像总余额的数值字段, 找不到返回 None。"""
    keys = ("available_balance", "availableBalance", "total_balance",
            "totalBalance", "balance", "total_points", "totalPoints",
            "available_points", "availablePoints", "points", "credit")
    if isinstance(obj, dict):
        for k in keys:
            v = obj.get(k)
            if isinstance(v, (int, float)):
                return v
        for v in obj.values():
            found = find_balance(v)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_balance(v)
            if found is not None:
                return found
    return None


def extract_items(obj):
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for k in ("list", "items", "records", "bills", "data"):
            v = obj.get(k)
            if isinstance(v, list):
                return v
            if isinstance(v, dict):
                got = extract_items(v)
                if got:
                    return got
    return []


def daily_grant_today(bills_res, today):
    """流水里找今日 daily_grant, 返回 (是否找到, 金额或None)。"""
    for item in extract_items(bills_res):
        txt = json.dumps(item, ensure_ascii=False)
        if "daily_grant" not in txt:
            continue
        # 日期可能为 ISO 字符串或秒/毫秒时间戳, 两种都认
        if today in txt:
            return True, find_balance(item)
        for ts in re.findall(r"\b(1[6-9]\d{8})(\d{3})?\b", txt):
            try:
                dt = datetime.fromtimestamp(int(ts[0]), BEIJING)
                if dt.date().isoformat() == today:
                    return True, find_balance(item)
            except Exception:
                pass
    return False, None


def snapshot(client):
    """查余额+流水, 返回 (balance, bills_res, 错误列表)。"""
    errors = []
    status, bal = client.req("GET", "/api/web/points/v1/balance", auth=True)
    balance = find_balance(bal) if status == 200 else None
    if status != 200:
        errors.append("balance " + err_text(status, bal))
    status, bills = client.req(
        "GET", "/api/web/points/v2/bills?paging.limit=20&type=all", auth=True)
    if status != 200:
        errors.append("bills_v2 " + err_text(status, bills))
        status, bills = client.req(
            "GET", "/api/web/points/v1/bills?paging.limit=20&type=all", auth=True)
        if status != 200:
            errors.append("bills_v1 " + err_text(status, bills))
            bills = {}
    return balance, bills, errors


def load_accounts():
    raw = os.environ.get("XIAOHUANXIONG_ACCOUNTS", "").strip()
    if not raw:
        return []
    accounts = json.loads(raw)
    return [accounts] if isinstance(accounts, dict) else accounts


def run_account(acct, index, public_key):
    name = acct.get("name") or ""
    phone = str(acct.get("phone") or "").strip()
    password = acct.get("password") or ""
    label = f"{name}({mask(phone)})" if name else mask(phone)
    today = datetime.now(BEIJING).date().isoformat()
    base = {"index": index, "name": name, "phone": mask(phone),
            "status": "failed", "login_ok": False,
            "balance_before": None, "balance_after": None,
            "daily_grant_today_before": False,
            "daily_grant_today_after": False,
            "daily_grant_amount": None,
            "heartbeat": "", "setting_info": "", "error": ""}
    if not phone or not password:
        base["error"] = "缺少手机号或密码, 跳过"
        print(f"[FAIL] {label}: {base['error']}")
        return base
    c = Client(phone)
    try:
        ok, status, res = c.login(phone, password, public_key)
    except Exception as e:
        base["error"] = f"登录请求失败: {e}"
        print(f"[FAIL] {label}: {base['error']}")
        return base
    if not ok:
        base["error"] = "登录失败 " + err_text(status, res)
        if is_captcha_block(status, res):
            base["error"] += "（疑似验证码/风控, 已停, 不绕）"
        print(f"[FAIL] {label}: {base['error']}")
        return base
    base["login_ok"] = True
    print(f"[OK] {label}: 登录成功")
    # 领取链路可观测: 前快照 -> 心跳 -> setting_info -> 后快照
    try:
        bal, bills, errs = snapshot(c)
        base["balance_before"] = bal
        got, amt = daily_grant_today(bills, today)
        base["daily_grant_today_before"] = got
        if amt is not None:
            base["daily_grant_amount"] = amt
        if errs:
            base["error"] = "; ".join(errs)
    except Exception as e:
        base["error"] = f"登录成功但查余额/流水失败: {e}"
    for label_step, method, path in (
            ("heartbeat", "POST", "/api/web/auth/v1/devices_current_heartbeat"),
            ("setting_info", "GET", "/api/web/office/v3/setting_info")):
        try:
            status, res = c.req(method, path,
                                data={} if method == "POST" else None, auth=True)
            base[label_step] = err_text(status, res) if status != 200 else "ok"
            if is_captcha_block(status, res):
                base["error"] = (f"{label_step} 疑似验证码/风控, 已停, 不绕: "
                                 + err_text(status, res))
                print(f"[FAIL] {label}: {base['error']}")
                return base
        except Exception as e:
            base[label_step] = f"请求失败: {e}"
    if os.getenv("XIAOHUANXIONG_ONBOARDING_GRANT") == "1":
        for kind in ("desktop", "mobile"):
            status, res = c.req(
                "POST", f"/api/web/{kind}/v1/login/points/grant",
                data={}, auth=True)
            print(f"  首登礼包 {kind}: {err_text(status, res)}")
    try:
        bal, bills, errs = snapshot(c)
        base["balance_after"] = bal
        got, amt = daily_grant_today(bills, today)
        base["daily_grant_today_after"] = got
        if amt is not None:
            base["daily_grant_amount"] = amt
        if errs and not base["error"]:
            base["error"] = "; ".join(errs)
    except Exception as e:
        if not base["error"]:
            base["error"] = f"复查余额/流水失败: {e}"
    increased = (isinstance(base["balance_before"], (int, float)) and
                 isinstance(base["balance_after"], (int, float)) and
                 base["balance_after"] > base["balance_before"])
    if base["daily_grant_today_after"] or increased:
        base["status"] = "ok"
        base["error"] = ""
        print(f"[OK] {label}: 今日300已确认到账 "
              f"余额 {base['balance_before']} -> {base['balance_after']}")
    else:
        base["status"] = "unconfirmed"
        if not base["error"]:
            base["error"] = ("登录成功但流水未见今日daily_grant、余额未涨, "
                             "可能需弹窗手动领取或机制不同, 待首跑核对")
        print(f"[UNCONFIRMED] {label}: {base['error']} "
              f"余额 {base['balance_before']} -> {base['balance_after']}")
    return base


def write_result(result):
    parent = os.path.dirname(RESULT_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(RESULT_PATH, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)


def check_config():
    aes_self_test()
    print("AES-128 已知向量自测: ok")
    key = fetch_public_key()
    print(f"publicKey: 已从官网登录页动态提取, 长度={len(key)}（值不打印）")
    try:
        accounts = load_accounts()
        print(f"XIAOHUANXIONG_ACCOUNTS: {len(accounts)} 个账号"
              + "".join(f" [{a.get('name','')} {mask(a.get('phone',''))}]"
                        for a in accounts))
    except Exception as e:
        print(f"XIAOHUANXIONG_ACCOUNTS 解析失败: {e}")
        return False
    return len(key) == 16


def main():
    if "--check-config" in sys.argv or "--self-test" in sys.argv:
        sys.exit(0 if check_config() else 1)
    aes_self_test()
    try:
        accounts = load_accounts()
        public_key = fetch_public_key()
    except Exception as e:
        write_result({"generated_at": datetime.now(BEIJING).isoformat(timespec="seconds"),
                      "status": "error",
                      "summary": {"accounts": 0, "success": 0, "failed": 0,
                                  "unconfirmed": 0},
                      "accounts": [], "error": f"配置/取publicKey失败: {e}"})
        print(f"配置/取publicKey失败: {e}")
        sys.exit(1)
    if not accounts:
        write_result({"generated_at": datetime.now(BEIJING).isoformat(timespec="seconds"),
                      "status": "error",
                      "summary": {"accounts": 0, "success": 0, "failed": 0,
                                  "unconfirmed": 0},
                      "accounts": [],
                      "error": "没有账号: 请设 XIAOHUANXIONG_ACCOUNTS(JSON列表)"})
        print("没有账号: 请设 XIAOHUANXIONG_ACCOUNTS(JSON列表)")
        sys.exit(2)
    print(f"共 {len(accounts)} 个账号, 开始逐个登录领每日 300 积分")
    results = []
    for i, acct in enumerate(accounts, 1):
        results.append(run_account(acct, i, public_key))
        time.sleep(2)
    ok = sum(1 for r in results if r["status"] == "ok")
    unc = sum(1 for r in results if r["status"] == "unconfirmed")
    summary = {"accounts": len(results), "success": ok,
               "failed": len(results) - ok - unc, "unconfirmed": unc}
    write_result({"generated_at": datetime.now(BEIJING).isoformat(timespec="seconds"),
                  "status": "ok" if ok == len(results) else "partial",
                  "summary": summary, "accounts": results})
    print(f"完成: 成功 {ok}/{len(results)}, 未确认 {unc}")
    sys.exit(0 if ok == len(results) else 1)


if __name__ == "__main__":
    main()
