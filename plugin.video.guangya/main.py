# -*- coding: utf-8 -*-
import json
import os
import re
import sys
import time
from urllib.parse import parse_qsl, quote, urlencode

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "lib"))
import api  # noqa: E402

ADDON = xbmcaddon.Addon()
HANDLE = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else -1
BASE = "plugin://%s/" % ADDON.getAddonInfo("id")
VIDEO_EXT = (".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".flv", ".rmvb", ".iso", ".webm", ".mpg", ".mpeg", ".m4v")


def log(*a):
    if ADDON.getSettingBool("debug"):
        xbmc.log("[guangya] " + " ".join(str(x) for x in a), xbmc.LOGINFO)


def url(**kw):
    return BASE + "?" + urlencode(kw)


def notify(msg):
    xbmcgui.Dialog().notification("光鸭云盘", msg, xbmcgui.NOTIFICATION_INFO, 4000)


# ---------------- 二维码登录 ----------------
_BACK_ACTIONS = {10, 92}  # ACTION_PREVIOUS_MENU / ACTION_NAV_BACK
for _name in ("ACTION_PREVIOUS_MENU", "ACTION_NAV_BACK"):
    _v = getattr(xbmcgui, _name, None)
    if isinstance(_v, int):
        _BACK_ACTIONS.add(_v)


class QrLoginDialog(xbmcgui.WindowDialog):
    """显示登录二维码,轮询期间按返回键取消。"""

    def __init__(self, png_path, url, seconds):
        super(QrLoginDialog, self).__init__()
        self.cancelled = False
        self._countdown = None
        self.show()
        width = self.getWidth() or 1280
        height = self.getHeight() or 720
        img = min(420, height - 300)
        if img < 200:
            img = 200
        x = (width - img) // 2
        y = 90
        self.addControl(xbmcgui.ControlLabel(
            0, 20, width, 40, "光鸭云盘 - 二维码登录",
            font="font13", textColor="0xFFFFFFFF", alignment=2))
        self.addControl(xbmcgui.ControlImage(x, y, img, img, png_path))
        hint_y = y + img + 16
        self.addControl(xbmcgui.ControlLabel(
            0, hint_y, width, 30, "打开光鸭 App 扫码登录",
            font="font13", textColor="0xFFFFFFFF", alignment=2))
        self.addControl(xbmcgui.ControlLabel(
            0, hint_y + 34, width, 30, url,
            font="font13", textColor="0xFFAAAAAA", alignment=2))
        self._countdown = xbmcgui.ControlLabel(
            0, hint_y + 68, width, 30, "",
            font="font13", textColor="0xFFFFFFFF", alignment=2)
        self.addControl(self._countdown)
        self.set_countdown(seconds)

    def set_countdown(self, seconds):
        if self._countdown is not None:
            self._countdown.setLabel("剩余 %d 秒,按返回键取消" % max(0, int(seconds)))

    def onAction(self, action):
        if action.getId() in _BACK_ACTIONS:
            self.cancelled = True
            self.close()


def _state_path():
    import xbmcvfs
    d = xbmcvfs.translatePath(ADDON.getAddonInfo("profile"))
    if not xbmcvfs.exists(d):
        xbmcvfs.mkdirs(d)
    return os.path.join(d, "state.json")


def load_state():
    try:
        with open(_state_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(**kw):
    st = load_state()
    st.update(kw)
    with open(_state_path(), "w", encoding="utf-8") as f:
        json.dump(st, f)


def logged_in():
    st = load_state()
    return bool(st.get("access_token") or st.get("refresh_token"))


def client():
    st = load_state()
    dev = st.get("device_id")
    if not dev:
        dev = api.new_device_id()
        save_state(device_id=dev)

    def save(at, rt, exp):
        save_state(access_token=at, refresh_token=rt or "", expires_at=exp)

    return api.Client(dev, st.get("access_token", ""), st.get("refresh_token", ""),
                      float(st.get("expires_at") or 0), on_token=save, log=log)


# ---------------- 登录 ----------------
def action_login():
    c = client()
    phone = ADDON.getSetting("phone").strip()
    dlg = xbmcgui.Dialog()
    phone = dlg.input("手机号(含区号,如 +86 13800138000)", defaultt=phone)
    if not phone:
        return
    ADDON.setSetting("phone", phone)
    try:
        init = c.sms_init(phone)
        captcha = init.get("captcha_token")
        if not captcha:
            # 源码注释:init 可能返回需要人机验证的 url
            dlg.ok("需要人机验证", "服务器要求人机验证,Kodi 内无法完成。\n请改用「手动填入令牌」登录。\n%s" % (init.get("url") or init))
            return
        sent = c.sms_send(phone, captcha)
        vid = sent.get("verification_id")
        if not vid:
            dlg.ok("发送验证码失败", str(sent)[:300])
            return
        code = dlg.input("短信验证码", type=xbmcgui.INPUT_NUMERIC)
        if not code:
            return
        ver = c.sms_verify(vid, code)
        vtoken = ver.get("verification_token")
        if not vtoken:
            dlg.ok("验证码校验失败", str(ver)[:300])
            return
        res = c.sms_signin(code, vtoken, phone, captcha)
        if res.get("access_token"):
            notify("登录成功")
        else:
            dlg.ok("登录失败", str(res)[:300])
    except Exception as e:  # noqa: BLE001
        dlg.ok("登录出错", str(e))


def action_token_login():
    dlg = xbmcgui.Dialog()
    rt = dlg.input("填入 refresh_token(推荐,可自动续期)")
    at = ""
    if not rt:
        at = dlg.input("或仅填入 access_token(会过期)")
        if not at:
            return
    save_state(refresh_token=rt, access_token=at, expires_at=1 if rt and not at else 0)  # 强制首次刷新
    if rt and not at:
        try:
            client().refresh()
            notify("令牌有效,已登录")
        except Exception as e:  # noqa: BLE001
            dlg.ok("令牌无效", str(e))
    else:
        notify("已保存")


def action_qr_login():
    """二维码登录:生成授权二维码,显示在电视上,轮询等用户在光鸭 App 里扫码确认。"""
    try:
        import qrcode_gen
    except Exception as e:  # noqa: BLE001
        xbmcgui.Dialog().ok("二维码登录不可用", "二维码生成模块加载失败:\n%s" % e)
        return
    dlg = xbmcgui.Dialog()
    try:
        start = client().device_code_start()
    except Exception as e:  # noqa: BLE001
        dlg.ok("二维码登录失败", str(e)[:300])
        return
    url = api.select_device_url(start)
    code = start.get("device_code")
    if not url or not code:
        dlg.ok("二维码登录失败", "账号服务未返回设备授权地址")
        return
    try:
        expires_in = int(start.get("expires_in") or 600)
    except (TypeError, ValueError):
        expires_in = 600
    try:
        interval = max(2, int(start.get("interval") or 3))
    except (TypeError, ValueError):
        interval = 3
    deadline = time.time() + expires_in
    png_path = os.path.join(os.path.dirname(_state_path()), "qr-login.png")
    try:
        qrcode_gen.write_qr_png(url, png_path, scale=8, border=4)
    except Exception as e:  # noqa: BLE001
        dlg.ok("生成二维码失败", str(e)[:300])
        return
    win = QrLoginDialog(png_path, url, expires_in)
    errors = 0
    try:
        while not win.cancelled and time.time() < deadline:
            win.set_countdown(deadline - time.time())
            waited = 0.0
            while waited < interval and not win.cancelled:
                xbmc.sleep(200)
                waited += 0.2
            if win.cancelled:
                break
            try:
                res = client().device_code_poll(code)
            except Exception:  # noqa: BLE001
                errors += 1
                if errors >= 3:
                    dlg.ok("二维码登录失败", "轮询授权状态时网络连续失败,请检查网络后重试")
                    return
                continue
            errors = 0
            status = api.poll_device_status(res)
            if status == "ok":
                exp = res.get("expires_in")
                try:
                    exp_at = time.time() + float(exp) - 60 if exp else 0.0
                except (TypeError, ValueError):
                    exp_at = 0.0
                save_state(access_token=res.get("access_token"),
                           refresh_token=res.get("refresh_token"),
                           expires_at=exp_at)
                notify("登录成功")
                return
            if status == "denied":
                dlg.ok("已取消登录", "已在手机上取消授权")
                return
            if status == "expired":
                break
            if status == "error":
                dlg.ok("二维码登录失败", str(res)[:300])
                return
            # pending:继续等
    finally:
        try:
            win.close()
        except Exception:  # noqa: BLE001
            pass
    if not win.cancelled:
        dlg.ok("二维码已过期", "请重新发起二维码登录")


def action_logout():
    save_state(access_token="", refresh_token="", expires_at=0)
    notify("已退出登录")


# ---------------- 浏览 ----------------
def add_dir(label, export_id=None, **kw):
    li = xbmcgui.ListItem(label=label)
    _icon = ADDON.getAddonInfo("icon")
    li.setArt({"icon": _icon, "thumb": _icon})
    if export_id:
        li.addContextMenuItems([("导出为 STRM 到本地(用于影视墙)", "RunPlugin(%s)" % url(action="export", parent=export_id, name=label))])
    xbmcplugin.addDirectoryItem(HANDLE, url(**kw), li, True)


def add_video(it):
    li = xbmcgui.ListItem(label=it["name"])
    li.setProperty("IsPlayable", "true")
    try:  # Kodi 20+
        li.getVideoInfoTag().setTitle(it["name"])
    except AttributeError:  # Kodi 19
        li.setInfo("video", {"title": it["name"]})
    xbmcplugin.addDirectoryItem(HANDLE, url(action="play", file_id=it["id"], name=it["name"]), li, False)


def looks_like_video(it):
    if it["file_type"] == 2:
        return True
    return it["name"].lower().endswith(VIDEO_EXT)


def action_root():
    if not logged_in():
        notify("请先在设置中登录")
        ADDON.openSettings()
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return
    add_dir("[全部视频]", action="videos", page=0)
    add_dir("[我的文件]", action="list", parent="", page=0)
    add_dir("[同步已导出的目录到 STRM]", action="sync_all")
    xbmcplugin.endOfDirectory(HANDLE)


def render(resp, page, page_size, next_kw, only_video=False):
    items = [api.normalize(i) for i in api.extract_items(resp)]
    for it in items:
        if not it["id"]:
            continue
        if it["is_dir"]:
            add_dir(it["name"], export_id=it["id"], action="list", parent=it["id"], page=0)
        elif looks_like_video(it) or only_video:
            add_video(it)
    total = api.extract_total(resp)
    has_more = (total is not None and (page + 1) * page_size < total) or (total is None and len(items) >= page_size)
    if has_more:
        kw = dict(next_kw)
        kw["page"] = page + 1
        add_dir("下一页 >>", **kw)
    xbmcplugin.setContent(HANDLE, "videos")
    xbmcplugin.endOfDirectory(HANDLE)


def action_list(params):
    page = int(params.get("page", 0))
    size = ADDON.getSettingInt("page_size") or 100
    parent = params.get("parent", "")
    try:
        resp = client().files(parent, page, size)
    except Exception as e:  # noqa: BLE001
        xbmcgui.Dialog().ok("获取列表失败", str(e))
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return
    render(resp, page, size, {"action": "list", "parent": parent})


def action_videos(params):
    page = int(params.get("page", 0))
    size = ADDON.getSettingInt("page_size") or 100
    try:
        resp = client().videos(page, size)
    except Exception as e:  # noqa: BLE001
        xbmcgui.Dialog().ok("获取视频列表失败", str(e))
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return
    render(resp, page, size, {"action": "videos"}, only_video=True)


# ---------------- 播放 ----------------
def action_play(params):
    fid = params.get("file_id")
    try:
        resp = client().download_url(fid)
        link = api.extract_url(resp)
    except Exception as e:  # noqa: BLE001
        xbmcgui.Dialog().ok("获取播放链接失败", str(e))
        xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())
        return
    if not link:
        xbmcgui.Dialog().ok("没有拿到播放链接", "接口返回里找不到 http 链接。开启调试日志后重试,把日志发给开发者。")
        xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())
        return
    hdr = "&".join("%s=%s" % (k, quote(v, safe="")) for k, v in api.play_headers().items())
    li = xbmcgui.ListItem(path=link + "|" + hdr)
    xbmcplugin.setResolvedUrl(HANDLE, True, li)


# ---------------- 导出 STRM(影视墙) ----------------
BAD_CHARS = re.compile(r'[\\/:*?"<>|]')


def safe_name(name):
    n = BAD_CHARS.sub("_", name or "").strip().rstrip(".")
    return n or "_"


def iter_dir(c, parent_id, size=100):
    """逐页遍历一个目录,产出规范化后的条目。"""
    page = 0
    while True:
        resp = c.files(parent_id, page, size)
        items = [api.normalize(i) for i in api.extract_items(resp)]
        for it in items:
            if it["id"]:
                yield it
        total = api.extract_total(resp)
        more = (total is not None and (page + 1) * size < total) or (total is None and len(items) >= size)
        if not more or not items:
            return
        page += 1
        time.sleep(0.15)


def walk_export(c, parent_id, local_dir, prog, stats, depth=0):
    if depth > 12 or prog.iscanceled():
        return
    os.makedirs(local_dir, exist_ok=True)
    for it in iter_dir(c, parent_id):
        if prog.iscanceled():
            return
        stats["seen"] = stats.get("seen", 0) + 1
        if len(stats.setdefault("sample", [])) < 4:
            stats["sample"].append(it["raw"])
        name = safe_name(it["name"])
        if it["is_dir"]:
            walk_export(c, it["id"], os.path.join(local_dir, name), prog, stats, depth + 1)
        elif looks_like_video(it):
            stem = os.path.splitext(name)[0]
            target = os.path.join(local_dir, stem + ".strm")
            if os.path.exists(target):
                stats["skipped"] += 1
                continue
            with open(target, "w", encoding="utf-8") as f:
                f.write(url(action="play", file_id=it["id"]))
            stats["created"] += 1
            prog.update(0, "已生成 %d 个,跳过 %d 个\n%s" % (stats["created"], stats["skipped"], stem))
        time.sleep(0.02)


PROFILE_STRM_SPECIAL = "special://profile/addon_data/plugin.video.guangya/strm"


def _default_setting_value():
    """默认目录的设置值:Kodi 自己的数据目录(special://),所有平台一致,不依赖安卓存储权限。"""
    return PROFILE_STRM_SPECIAL


def default_strm_root():
    import xbmcvfs
    return os.path.join(xbmcvfs.translatePath(ADDON.getAddonInfo("profile")), "strm")


def strm_root():
    import xbmcvfs
    base = (ADDON.getSetting("strm_dir") or "").strip()
    if not base:
        return default_strm_root()
    try:
        return xbmcvfs.translatePath(base)
    except Exception:  # noqa: BLE001
        return base


def display_path(local_dir):
    """把默认目录下的真实路径显示成 special:// 写法,可直接粘贴到「添加视频源」。"""
    root = os.path.abspath(default_strm_root())
    p = os.path.abspath(local_dir)
    if p == root or p.startswith(root + os.sep):
        rel = os.path.relpath(p, root).replace(os.sep, "/")
        return PROFILE_STRM_SPECIAL + ("" if rel == "." else "/" + rel)
    return local_dir


def run_export(parent_id, name, local_root=None, interactive=True):
    dlg = xbmcgui.Dialog()
    local_root = local_root or strm_root()
    if not local_root:
        return None
    local_dir = os.path.join(local_root, safe_name(name or "光鸭云盘"))
    try:
        os.makedirs(local_dir, exist_ok=True)
    except OSError as e:
        if getattr(e, "errno", None) not in (13, 30):
            raise
        # 目录不可写(如安卓没有存储权限):回落到插件默认目录
        fallback_root = default_strm_root()
        if os.path.abspath(local_root) == os.path.abspath(fallback_root):
            dlg.ok("导出出错", "默认目录也不可写,请在设置里换一个可写目录。")
            return None
        ADDON.setSetting("strm_dir", _default_setting_value())
        notify("原目录不可写,已改用默认目录")
        local_root = fallback_root
        local_dir = os.path.join(local_root, safe_name(name or "光鸭云盘"))
        try:
            os.makedirs(local_dir, exist_ok=True)
        except OSError as e2:
            dlg.ok("导出出错", "%s\n已生成 0 个文件" % e2)
            return None
    prog = xbmcgui.DialogProgress()
    prog.create("导出 STRM", "正在扫描 %s ..." % name)
    stats = {"created": 0, "skipped": 0}
    try:
        walk_export(client(), parent_id, local_dir, prog, stats)
    except Exception as e:  # noqa: BLE001
        prog.close()
        dlg.ok("导出出错", "%s\n已生成 %d 个文件" % (e, stats["created"]))
        return None
    cancelled = prog.iscanceled()
    prog.close()
    if stats["created"] + stats["skipped"] == 0:
        show_diag("导出结果为 0:接口返回的条目样本", stats)
        return None
    # 记住导出过的目录,之后可一键同步
    st = load_state()
    exports = [e for e in st.get("exports", []) if e.get("id") != parent_id]
    exports.append({"id": parent_id, "name": name, "path": local_dir})
    save_state(exports=exports)
    if interactive:
        msg = "%s完成:新增 %d 个 STRM,已存在跳过 %d 个。\n输出目录(可作为视频源路径):\n%s" % (
            "已取消," if cancelled else "", stats["created"], stats["skipped"], display_path(local_dir))
        if dlg.yesno("导出完成", msg + "\n\n现在更新视频库吗?(需已把该目录添加为视频源)"):
            xbmc.executebuiltin("UpdateLibrary(video)")
    return {"created": stats["created"], "skipped": stats["skipped"], "cancelled": cancelled}


def show_diag(title, stats):
    raw = json.dumps(stats.get("sample", []), ensure_ascii=False, indent=1)
    text = "共读到 %d 个条目,但没有识别出视频或子目录。\n请把下面内容截图发给开发者:\n\n%s" % (stats.get("seen", 0), raw[:3500])
    xbmcgui.Dialog().textviewer(title, text)


def action_diagnose():
    """诊断:读取根目录第一页,显示接口原始返回的字段。"""
    try:
        resp = client().files("", 0, 5)
    except Exception as e:  # noqa: BLE001
        xbmcgui.Dialog().ok("读取失败", str(e))
        return
    raw = json.dumps(resp, ensure_ascii=False, indent=1)
    xbmcgui.Dialog().textviewer("根目录原始返回(截图发给开发者)", raw[:3800])


def action_export(params):
    run_export(params.get("parent", ""), params.get("name", "光鸭云盘"))


def action_sync_all():
    """增量同步:重新扫描之前导出过的每个目录,只给新增视频生成 STRM。"""
    dlg = xbmcgui.Dialog()
    exports = load_state().get("exports", [])
    if not exports:
        dlg.ok("没有可同步的目录", "请先在目录上按右键/菜单键,选择「导出为 STRM 到本地」。")
        return
    created = skipped = done = 0
    for e in exports:
        r = run_export(e["id"], e["name"], os.path.dirname(e["path"]), interactive=False)
        if not r:
            continue
        done += 1
        created += r["created"]
        skipped += r["skipped"]
        if r["cancelled"]:
            break
    if not done:
        return
    msg = "已同步 %d 个目录:新增 %d 个 STRM,已存在跳过 %d 个。" % (done, created, skipped)
    if dlg.yesno("同步完成", msg + "\n\n现在更新视频库吗?"):
        xbmc.executebuiltin("UpdateLibrary(video)")


def router(qs):
    params = dict(parse_qsl(qs.lstrip("?")))
    act = params.get("action")
    if act == "login":
        action_login()
    elif act == "qr_login":
        action_qr_login()
    elif act == "token_login":
        action_token_login()
    elif act == "logout":
        action_logout()
    elif act == "list":
        action_list(params)
    elif act == "videos":
        action_videos(params)
    elif act == "play":
        action_play(params)
    elif act == "diagnose":
        action_diagnose()
    elif act == "export":
        action_export(params)
    elif act == "sync_all":
        action_sync_all()
    else:
        action_root()


if __name__ == "__main__":
    router(sys.argv[2] if len(sys.argv) > 2 else "")
