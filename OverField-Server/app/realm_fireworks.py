"""Operator settings for the native public-plaza fireworks show."""
import re


def validate(data):
    if data == {}:
        return {}
    if not isinstance(data, dict):
        raise ValueError("需要烟花设置对象。")
    if data == {"mode": "disabled"}:
        return data
    if data.keys() != {"mode", "start", "minutes"} or data["mode"] != "daily":
        raise ValueError("请选择原活动排期、每日定时或关闭烟花。")
    if not isinstance(data["start"], str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", data["start"]):
        raise ValueError("请按 HH:MM 填写北京时间。")
    if type(data["minutes"]) is not int or not 1 <= data["minutes"] <= 10:
        raise ValueError("烟花时长须为 1 到 10 分钟。")
    return data
