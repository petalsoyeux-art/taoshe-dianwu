import json
from datetime import datetime
from math import asin, cos, isfinite, radians, sin, sqrt
from pathlib import Path
from secrets import token_urlsafe
import re


SITE = json.loads(Path(__file__).with_name("photo_site.json").read_text(encoding="utf-8"))
UPLOAD_TICKET_SECONDS = 300
UPLOAD_TICKET_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def verify_position(position, received_at):
    if not isinstance(position, dict):
        raise ValueError("请先获取手机当前位置，再提交照片")
    try:
        latitude, longitude, accuracy = (position[key] for key in ("latitude", "longitude", "accuracy"))
        if any(type(value) not in (int, float) or not isfinite(value)
               for value in (latitude, longitude, accuracy)):
            raise ValueError
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError
        observed = datetime.fromisoformat(position["observed_at"].replace("Z", "+00:00"))
        age = (received_at - observed).total_seconds()
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as error:
        raise ValueError("手机定位数据无效，请重新获取定位") from error
    if not -10 <= age <= SITE["max_age_s"]:
        raise ValueError("手机定位已过期，请重新获取定位")
    if not 0 < accuracy <= SITE["max_accuracy_m"]:
        raise ValueError("定位精度不足，请在酒店内到信号较好的位置重试")

    origin, target = radians(SITE["latitude"]), radians(latitude)
    dlon = radians(longitude - SITE["longitude"])
    term = sin((target - origin) / 2) ** 2 + cos(origin) * cos(target) * sin(dlon / 2) ** 2
    distance = 6378137 * 2 * asin(sqrt(min(1, max(0, term))))
    if distance > SITE["radius_m"]:
        raise ValueError("当前位置不在陶舍酒店西站店允许范围内")
    if distance + accuracy > SITE["radius_m"]:
        raise ValueError("定位精度不足，请在酒店内到信号较好的位置重试")


def authorize_upload(cache, user, kind, reference, count, position, at):
    verify_position(position, at)
    ticket = token_urlsafe(32)
    cache.set_value(
        "taoshe-photo-upload:" + ticket,
        (user, kind, reference, count),
        expires_in_sec=UPLOAD_TICKET_SECONDS,
    )
    return ticket


def verify_upload_ticket(cache, ticket, user, kind, reference, count, *, renew=False):
    expected = (user, kind, reference, count)
    if (not isinstance(ticket, str) or not UPLOAD_TICKET_PATTERN.fullmatch(ticket)
            or cache.get_value("taoshe-photo-upload:" + ticket) != expected):
        raise ValueError("照片上传核验已失效，请直接点击提交重试")
    if renew:
        cache.set_value("taoshe-photo-upload:" + ticket, expected, expires_in_sec=UPLOAD_TICKET_SECONDS)
