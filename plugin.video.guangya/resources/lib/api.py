# -*- coding: utf-8 -*-
"""光鸭云盘最小 API 客户端(基于 guangyaclient 0.0.2 的接口,使用 requests,兼容 Kodi 内置 Python 3.8+)。"""
import json
import secrets
import time
import uuid
from hashlib import md5

import urllib.error
import urllib.request

CLIENT_ID = "aMe-8VSlkrbQXpUR"
# 设备码(二维码)登录用的公开 client_id,与光鸭 Skill 一致;轮询时无需 client_secret。
DEVICE_CLIENT_ID = "atcFkeidp8ndm9yC"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
ACCOUNT = "https://account.guangyapan.com"
API = "https://api.guangyapan.com"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36")
REFERER = "https://www.guangyapan.com/"


class ApiError(Exception):
    pass


class HttpStatus(ApiError):
    def __init__(self, status, body=""):
        ApiError.__init__(self, "HTTP %s %s" % (status, body[:200]))
        self.status = status


def http_post(url, headers, body, timeout=20):
    """仅用标准库发 JSON POST,避免依赖 script.module.requests。返回 (状态码, 解析后的 JSON)。"""
    data = json.dumps(body).encode("utf-8") if body is not None else b""
    req = urllib.request.Request(url, data=data, method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        parsed = None
    return status, parsed, raw


def new_device_id():
    return md5(uuid.uuid4().bytes).hexdigest()


def traceparent():
    return "00-%s-%s-01" % (secrets.token_hex(16), secrets.token_hex(8))


def play_headers():
    """播放时附带给 Kodi 的请求头。"""
    return {"User-Agent": UA, "Referer": REFERER}


class Client(object):
    def __init__(self, device_id, access_token="", refresh_token="", expires_at=0.0, on_token=None, log=None):
        self.device_id = device_id or new_device_id()
        self.access_token = access_token or ""
        self.refresh_token_value = refresh_token or ""
        self.expires_at = float(expires_at or 0)
        self.on_token = on_token  # 令牌更新时回调,用于持久化
        self.log = log or (lambda *a: None)

    # ---------- 账号相关 ----------
    def _account_headers(self, client_id=None):
        return {
            "accept": "*/*",
            "content-type": "application/json",
            "origin": "https://www.guangyapan.com",
            "referer": REFERER,
            "user-agent": UA,
            "x-client-id": client_id or CLIENT_ID,
            "x-client-version": "0.0.1",
            "x-device-id": self.device_id,
            "x-device-model": "chrome%2F147.0.0.0",
            "x-device-name": "PC-Chrome",
            "x-device-sign": "wdi10.%s%s" % (self.device_id, secrets.token_hex(16)),
            "x-net-work-type": "NONE",
            "x-os-version": "MacIntel",
            "x-platform-version": "1",
            "x-protocol-version": "301",
            "x-provider-name": "NONE",
            "x-sdk-version": "9.0.2",
        }

    def _account_post(self, path, body, extra=None, client_id=None, timeout=20):
        h = self._account_headers(client_id)
        if extra:
            h.update(extra)
        status, parsed, raw = http_post(ACCOUNT + path, h, body, timeout=timeout)
        if parsed is None:
            raise ApiError("账号接口返回非 JSON: HTTP %s" % status)
        return parsed

    def device_code_start(self):
        """发起设备码(二维码)登录,返回设备授权信息。

        返回含 device_code / verification_uri_complete(或 short_uri_complete) /
        expires_in(秒) / interval(秒)。未授权前轮询只会得到 authorization_pending。
        """
        return self._account_post("/v1/auth/device/code", {
            "scope": "user",
            "client_id": DEVICE_CLIENT_ID,
            "meta": {"scene": "kodi_login", "device": "Kodi"},
        }, client_id=DEVICE_CLIENT_ID)

    def device_code_poll(self, device_code):
        """轮询设备码登录状态。未授权时返回含 error 的字典,不抛异常。"""
        return self._account_post("/v1/auth/token", {
            "grant_type": DEVICE_GRANT,
            "device_code": device_code,
            "client_id": DEVICE_CLIENT_ID,
        }, client_id=DEVICE_CLIENT_ID, timeout=10)

    def sms_init(self, phone):
        return self._account_post("/v1/shield/captcha/init", {
            "client_id": CLIENT_ID,
            "action": "POST:/v1/auth/verification",
            "device_id": self.device_id,
            "meta": {"phone_number": phone},
        })

    def sms_send(self, phone, captcha_token):
        return self._account_post("/v1/auth/verification", {
            "phone_number": phone, "target": "ANY", "client_id": CLIENT_ID,
        }, {"x-captcha-token": captcha_token})

    def sms_verify(self, verification_id, code):
        return self._account_post("/v1/auth/verification/verify", {
            "verification_id": verification_id,
            "verification_code": code,
            "client_id": CLIENT_ID,
        })

    def sms_signin(self, code, verification_token, phone, captcha_token):
        res = self._account_post("/v1/auth/signin", {
            "verification_code": code,
            "verification_token": verification_token,
            "username": phone,
            "client_id": CLIENT_ID,
        }, {"x-captcha-token": captcha_token})
        self._store_tokens(res)
        return res

    def refresh(self):
        if not self.refresh_token_value:
            raise ApiError("没有 refresh_token,请重新登录")
        res = self._account_post("/v1/auth/token", {
            "client_id": CLIENT_ID,
            "grant_type": "refresh_token",
            "refresh_token": self.refresh_token_value,
        }, {"x-action": "401"})
        if not res.get("access_token"):
            raise ApiError("刷新令牌失败: %s" % json.dumps(res, ensure_ascii=False)[:200])
        self._store_tokens(res)
        return res

    def _store_tokens(self, res):
        at = res.get("access_token")
        if not at:
            return
        self.access_token = at
        exp = res.get("expires_in")
        self.expires_at = time.time() + float(exp) - 60 if exp else 0.0
        self.refresh_token_value = res.get("refresh_token") or self.refresh_token_value
        if self.on_token:
            self.on_token(self.access_token, self.refresh_token_value, self.expires_at)

    # ---------- 业务接口 ----------
    def _api_headers(self):
        return {
            "accept": "application/json, text/plain, */*",
            "authorization": "Bearer %s" % self.access_token,
            "content-type": "application/json",
            "did": self.device_id,
            "dt": "4",
            "origin": "https://www.guangyapan.com",
            "referer": REFERER,
            "user-agent": UA,
            "traceparent": traceparent(),
        }

    def post(self, path, body):
        if not self.access_token and not self.refresh_token_value:
            raise ApiError("尚未登录")
        if self.refresh_token_value and self.expires_at and time.time() >= self.expires_at:
            self.refresh()
        url = API + path
        status, data, raw = http_post(url, self._api_headers(), body)
        if status == 401 and self.refresh_token_value:
            self.refresh()
            status, data, raw = http_post(url, self._api_headers(), body)
        if status >= 400:
            raise HttpStatus(status, raw.decode("utf-8", "replace"))
        if data is None:
            raise ApiError("接口返回非 JSON")
        self.log(path, json.dumps(data, ensure_ascii=False)[:1500])
        return data

    def files(self, parent_id="", page=0, page_size=100, file_types=None, res_type=None,
              order_by=0, sort_type=0):
        body = {"parentId": parent_id, "page": page, "pageSize": page_size,
                "orderBy": order_by, "sortType": sort_type}
        if file_types is not None:
            body["fileTypes"] = file_types
        if res_type is not None:
            body["resType"] = res_type
        return self.post("/userres/v1/file/get_file_list", body)

    def videos(self, page=0, page_size=100):
        # 与 guangyaclient.fs_video_list 一致:全部目录下的视频,按排序字段 3 倒序
        return self.files("*", page, page_size, file_types=[2], res_type=1, order_by=3, sort_type=1)

    def download_url(self, file_id):
        return self.post("/nd.bizuserres.s/v1/get_res_download_url", {"fileId": file_id})


# ---------- 对返回结构的宽松解析 ----------
# guangyaclient 源码只返回原始 JSON,字段名没有文档;这里对常见命名做兜底,
# 并在调试日志里记录原始返回,方便按真实字段微调。

def _first_list_of_dicts(obj, depth=0):
    if depth > 4:
        return None
    if isinstance(obj, list):
        if not obj or isinstance(obj[0], dict):
            return obj
        return None
    if isinstance(obj, dict):
        for key in ("list", "fileList", "files", "items", "records", "rows"):
            v = obj.get(key)
            if isinstance(v, list):
                return v
        for v in obj.values():
            found = _first_list_of_dicts(v, depth + 1)
            if found:
                return found
    return None


def extract_items(resp):
    return _first_list_of_dicts(resp) or []


def _pick(d, *keys, **kw):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return kw.get("default")


def normalize(item):
    name = _pick(item, "fileName", "name", "file_name", "title", default="")
    fid = _pick(item, "fileId", "id", "file_id", default="")
    size = _pick(item, "fileSize", "size", "file_size", default=0)
    is_dir = None
    # 实测:文件夹条目带 resType=2 且没有 fileSize / fileType(例如 "皇家赌场.1967" 名字里有点号但是文件夹);
    # guangyaclient 查"文件"时传的是 resType=1,所以 1 = 文件,2 = 文件夹。
    rt = item.get("resType")
    if rt in (1, 2):
        is_dir = (rt == 2)
    for k in (() if is_dir is not None else ("isDir", "is_dir", "isFolder", "dir", "folder")):
        if k in item and isinstance(item[k], (bool, int)):
            is_dir = bool(item[k])
            break
    if is_dir is None:
        t = str(_pick(item, "type", "fileCategory", default="")).lower()
        if t in ("dir", "folder", "directory"):
            is_dir = True
        elif _pick(item, "fileType", default=None) == 0 and not size:
            is_dir = True
        else:
            is_dir = ("." not in name) and not size
    return {
        "id": str(fid), "name": name, "size": size, "is_dir": is_dir,
        "file_type": _pick(item, "fileType", "file_type", default=None),
        "raw": item,
    }


def extract_total(resp):
    if isinstance(resp, dict):
        d = resp.get("data", resp)
        if isinstance(d, dict):
            for k in ("total", "totalCount", "count"):
                if isinstance(d.get(k), int):
                    return d[k]
    return None


def extract_url(obj, depth=0):
    """从下载接口返回里递归取出第一个 http(s) 链接,优先常见字段。"""
    if depth > 5:
        return None
    if isinstance(obj, str):
        return obj if obj.startswith("http") else None
    if isinstance(obj, dict):
        for k in ("signedURL", "signedUrl", "downloadUrl", "download_url", "url", "fileUrl"):
            v = obj.get(k)
            if isinstance(v, str) and v.startswith("http"):
                return v
        for v in obj.values():
            r = extract_url(v, depth + 1)
            if r:
                return r
    if isinstance(obj, list):
        for v in obj:
            r = extract_url(v, depth + 1)
            if r:
                return r
    return None


def select_device_url(resp):
    """从设备码返回里挑授权链接。只接受光鸭账号域名的 https 链接。"""
    if not isinstance(resp, dict):
        return ""
    for key in ("verification_uri_complete", "short_uri_complete"):
        u = resp.get(key)
        if isinstance(u, str) and u.startswith("https://account.guangyapan.com/"):
            return u
    return ""


def poll_device_status(resp):
    """解析设备码轮询结果: ok / pending / denied / expired / error。"""
    if isinstance(resp, dict) and resp.get("access_token"):
        return "ok"
    err = ""
    if isinstance(resp, dict):
        err = str(resp.get("error") or "").lower()
    if err in ("authorization_pending", "slow_down"):
        return "pending"
    if err == "access_denied":
        return "denied"
    if err in ("expired_token", "invalid_grant"):
        return "expired"
    return "error"
