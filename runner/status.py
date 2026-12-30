"""Reads what the player has: money, stones, event tokens. Once after all tasks, while the game is still open.

The bot knows where to look (assets/status.json in its repo). Only opens pages and reads them, buys nothing. A number
counts when two readings in a row agree; one that cannot be read is left out, so the portal keeps the older one."""
import logging
import re
import time
from datetime import date, timedelta

import numpy as np

from .check import BETWEEN_READINGS, MOST_READINGS, TIME_LIMIT, _read
from .config import Task

log = logging.getLogger("runner")
MOST_SCROLLS = 12
SAME_PICTURE = 8  # mean difference of the grey values, two pages that do not belong together have 30 and more


def steps_of(rule: dict) -> list[str]:
    return [name for page in rule.get("pages", []) for name in (
        page["entry"], page["page"], *page.get("override", {}), *page.get("read", {}).values(),
        *filter(None, (page.get("none"), page.get("until"))))]


def number(text: str) -> dict:
    """'390,241' -> value, '29/100' -> value and max. Nothing for a text that lost or won a character."""
    text = re.sub(r"[^\d,./]", "", text.replace("／", "/")).replace(".", ",")
    if match := re.fullmatch(r"(\d+)/(\d+)", text):
        return {"value": int(match[1]), "max": int(match[2])}
    return {"value": int(text.replace(",", ""))} if re.fullmatch(r"0|[1-9]\d{0,2}(,\d{3})+|[1-9]\d*", text) else {}


def last_day(text: str, today: date) -> str:
    """'2027/01/06 10:59' or '16日' (days left)."""
    if match := re.search(r"(20\d\d)/(\d\d)/(\d\d)", text):
        try:
            return date(*map(int, match.groups())).isoformat()
        except ValueError:
            return ""
    match = re.search(r"(\d{1,3})日", text)
    return (today + timedelta(days=int(match[1]))).isoformat() if match else ""


def collect(session, rule: dict) -> dict[str, dict]:
    """name -> value, and for some max, need (what is left in the shop costs that much) and until. value is None
    when the game shows that there is no such thing now, such as an event."""
    found: dict[str, dict] = {}
    for page in rule.get("pages", []):
        values = _page(session, page)
        missing = [name for name in page["read"] if name not in values]
        if missing:
            log.warning("Could not read %s", "、".join(missing))
        found.update(values)
    return found


def _page(session, page: dict) -> dict[str, dict]:
    task = Task("status", page["entry"], page.get("override", {}), TIME_LIMIT)
    if not session.run(task).ok:
        return {}
    time.sleep(BETWEEN_READINGS)
    if not _read(session, task, page["page"]):
        if page.get("none") and _read(session, task, page["none"]):
            return {name: {"value": None} for name in page["read"]}
        return {}
    values = {}
    for name, step in page["read"].items():
        before = {}
        for _ in range(MOST_READINGS):
            now = number(_read(session, task, step))
            if now and now == before:
                values[name] = now
                break
            before = now
            time.sleep(0.5)
    if "shop" in page and values:
        extra = {}
        if day := last_day(_read(session, task, page["until"]), date.today()) if "until" in page else "":
            extra["until"] = day
        need = shop_cost(session, page["shop"])
        if need is None:
            log.warning("Could not add up what is left in the shop")
        else:
            extra["need"] = need
        next(iter(values.values())).update(extra)
    return values


# Shop

def shop_cost(session, shop: dict) -> int | None:
    """What everything costs that can only be bought a limited number of times. Reads the whole list down, then up
    again, until two in a row give the same."""
    before = None
    for turn in range(MOST_READINGS):
        cost = _read_list(session, shop, 1 if turn % 2 == 0 else -1)
        if cost is not None and cost == before:
            return cost
        before = cost
    return None


def _read_list(session, shop: dict, direction: int) -> int | None:
    x1, y1, x2, y2 = shop["swipe"] if direction > 0 else (*shop["swipe"][2:], *shop["swipe"][:2])
    items: list[list] = []  # x, y in the whole list, costs that were read: cut off or misread once is no problem
    scrolled, image = 0, session.screenshot()
    for _ in range(MOST_SCROLLS):
        if image is None:
            return None
        for x, y, cost in cells_of(session.read_screen(image), image, shop):
            item = next((i for i in items if abs(i[0] - x) < 40 and abs(i[1] - y - scrolled) < 60), None)
            if item is None:
                items.append(item := [x, y + scrolled, set()])
            if cost is not None:
                item[2].add(cost)
        session.swipe(x1, y1, x2, y2)
        fresh = session.screenshot()
        moved = shift(image, fresh, shop["list"]) if fresh is not None else None
        if moved is None:
            return None
        if abs(moved) < 4:
            return sum(min(costs) for *_, costs in items) if items and all(len(i[2]) == 1 for i in items) else None
        scrolled, image = scrolled + moved, fresh
    return None


def cells_of(texts: list, image, shop: dict) -> list[tuple[float, float, int | None]]:
    """(x, y, cost of what is left) of each item with a limit. The cost is None when it is unclear or cut off, and 0
    when it costs something else."""
    # The same "1/1" is read with a wide "／" now and then
    middle = [(x + w / 2, y + h / 2, (x, y, w, h), text.replace("／", "/")) for (x, y, w, h), text, _ in texts]
    left, top, width, height = shop["list"]
    dx1, dy1, dx2, dy2 = shop["price"]
    cells = []
    for x, y, _, text in middle:
        if not re.search(shop["limited"], text) or not (left <= x <= left + width and top <= y <= top + height):
            continue
        times = _times_left(text, shop["left"])
        if times == 0:  # nothing left: the price can be gone, such as 購買完成
            cells.append((x, y, 0))
            continue
        prices = [(box, number(t)) for px, py, box, t in middle if dx1 <= px - x <= dx2 and dy1 <= py - y <= dy2]
        prices = [(box, found["value"]) for box, found in prices if "value" in found and "max" not in found]
        if times is None or len(prices) != 1:
            cells.append((x, y, None))
            continue
        box, price = prices[0]
        cells.append((x, y, 0 if _other_money(image, box, shop.get("other_money")) else price * times))
    return cells


def _times_left(text: str, pattern: str) -> int | None:
    """The pattern has either 'left', or 'bought' and 'limit', and 'again' when the text says the limit twice."""
    match = re.search(pattern, text)
    if not match:
        return None
    found = {name: int(value) for name, value in match.groupdict().items() if value is not None}
    if "left" in found:
        return found["left"]
    if found.get("again", found["limit"]) != found["limit"] or found["bought"] > found["limit"]:
        return None
    return found["limit"] - found["bought"]


def _other_money(image, price_box, colour: dict | None) -> bool:
    """Some items cost stones: their icon has another colour. It is left of the price, or read as a part of it."""
    if not colour:
        return False
    x, y, width, height = map(int, price_box)
    icon = image[y:y + height, max(0, x - colour["width"]):x + width, ::-1].reshape(-1, 3)
    inside = ((icon >= colour["lower"]) & (icon <= colour["upper"])).all(axis=1)
    return int(inside.sum()) >= colour["count"]


def shift(before, after, area) -> int | None:
    """By how many pixels the list moved up. None when the two pictures have nothing in common."""
    x, y, width, height = area
    old, new = (image[y:y + height, x:x + width:3].mean(axis=2) for image in (before, after))
    best, least = None, SAME_PICTURE
    for moved in range(-height * 3 // 4, height * 3 // 4 + 1):
        a, b = (old[moved:], new[:height - moved]) if moved >= 0 else (old[:moved], new[-moved:])
        difference = float(np.abs(a - b).mean())
        if difference < least:
            best, least = moved, difference
    return best
