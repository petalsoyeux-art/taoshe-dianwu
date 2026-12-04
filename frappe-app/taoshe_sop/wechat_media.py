"""Optional WeChat Official Account JS-SDK configuration for the staff portal."""
import json
from hashlib import sha1
from secrets import token_hex
from time import time
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import frappe


def enabled():
    return all(frappe.conf.get(key) for key in (
        "taoshe_wechat_app_id", "taoshe_wechat_app_secret", "taoshe_wechat_origin",
    ))


def valid_page(url, origin):
    if not isinstance(url, str) or not isinstance(origin, str) or len(url) > 2048 or "#" in url:
        return False
    try:
        page, registered = urlsplit(url), urlsplit(origin)
        return (
            page.scheme == registered.scheme == "https" and
            page.netloc == registered.netloc and page.hostname and
            not page.username and not page.password and
            registered.path in ("", "/") and not registered.query and
            page.path.rstrip("/") == "/taoshe-work"
        )
    except ValueError:
        return False


def signature(ticket, nonce, timestamp, url):
    data = f"jsapi_ticket={ticket}&noncestr={nonce}&timestamp={timestamp}&url={url}"
    return sha1(data.encode("utf-8")).hexdigest()


def get_from_wechat(path, *, query=None, payload=None):
    url = "https://api.weixin.qq.com/cgi-bin/" + path
    if query:
        url += "?" + urlencode(query)
    request = Request(url, data=json.dumps(payload).encode() if payload else None,
                      headers={"Content-Type": "application/json"} if payload else {})
    try:
        with urlopen(request, timeout=5) as response:
            result = json.loads(response.read(131072))
    except (OSError, ValueError, TypeError):
        result = None
    if not isinstance(result, dict) or result.get("errcode", 0) != 0:
        frappe.throw("微信相机与定位暂不可用，请重试或使用浏览器相机")
    return result


def config(url):
    if not enabled():
        return {"enabled": False}
    if not valid_page(url, frappe.conf.get("taoshe_wechat_origin")):
        frappe.throw("当前网址未配置微信应用域名")
    app_id = frappe.conf.get("taoshe_wechat_app_id")
    cache = frappe.cache
    key = "taoshe:wechat-jsapi-ticket:" + app_id
    ticket = cache.get_value(key)
    if not ticket:
        token = get_from_wechat("stable_token", payload={
            "grant_type": "client_credential", "appid": app_id,
            "secret": frappe.conf.get("taoshe_wechat_app_secret"), "force_refresh": False,
        }).get("access_token")
        if not token:
            frappe.throw("微信相机与定位暂不可用，请重试")
        result = get_from_wechat("ticket/getticket", query={"access_token": token, "type": "jsapi"})
        ticket = result.get("ticket")
        if not ticket or not isinstance(result.get("expires_in"), int):
            frappe.throw("微信相机与定位暂不可用，请重试")
        cache.set_value(key, ticket, expires_in_sec=max(1, result["expires_in"] - 120))
    timestamp, nonce = int(time()), token_hex(16)
    return {
        "enabled": True, "appId": app_id, "timestamp": timestamp, "nonceStr": nonce,
        "signature": signature(ticket, nonce, timestamp, url),
    }
