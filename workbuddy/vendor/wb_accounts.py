"""wb_accounts 轻量垫片 —— 仅为 wb_tasks 提供 http_json / urlopen 两个网络函数。

签名与原模块保持一致（含 proxy 参数，云端恒为直连 ""）。
"""
import json
import ssl
import time
import urllib.error
import urllib.request


class TLSVerifyError(Exception):
    pass


def _retryable(exc):
    if isinstance(exc, (urllib.error.URLError, ssl.SSLError, ConnectionError, TimeoutError)):
        return True
    if isinstance(exc, urllib.error.HTTPError) and exc.code in (429, 500, 502, 503, 504):
        return True
    return False


def urlopen(req, timeout=30, proxy=""):
    """urlopen with a real TLS context (proxy 恒为直连，参数只为兼容签名)。"""
    ctx = ssl.create_default_context()
    return urllib.request.urlopen(req, timeout=timeout, context=ctx)


def http_json(url, data=None, method=None, headers=None, timeout=30,
              retries=3, backoff=1.0, log=None, proxy=""):
    """urlopen + json decode with retries（与原模块同语义）。"""
    attempts = max(1, int(retries or 1))
    last = None
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(
            url, data=data,
            method=method or ("POST" if data is not None else "GET"),
            headers=headers or {},
        )
        try:
            with urlopen(req, timeout=timeout, proxy=proxy) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last = exc
            if attempt >= attempts or not _retryable(exc):
                break
            if log:
                log("network retry %d/%d after %s" % (attempt, attempts, exc))
            time.sleep(backoff * attempt)
    raise last
