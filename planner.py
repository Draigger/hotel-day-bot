"""Decides which room each arriving guest gets. Pure functions: no network, easy to test."""
import re

import numpy as np
from scipy.optimize import linear_sum_assignment

SIZE = {"single": 0, "double": 1, "family": 2}
NEVER = 10**6
UNKNOWN = 10**5  # "we do not know when this room will be free"


def minutes(value):
    """'14:05', '2:05pm', '2pm' or an ISO timestamp -> minutes after midnight (None if unreadable)."""
    value = re.sub(r"^\d{4}-\d\d-\d\d[T ]", "", str(value or "").strip())
    m = re.search(r"(?:^|\s)(\d{1,2})(?:[:.](\d{2}))?(?::\d{2}(?:\.\d+)?)?\s*([ap])?\.?m?", value, re.I)
    if not m:
        return None
    h, mi, half = int(m[1]), int(m[2] or 0), (m[3] or "").lower()
    if half:
        h = h % 12 + (12 if half == "p" else 0)
    return h * 60 + mi if h < 24 and mi < 60 else None


def cost(booking, room, now):
    """Lower is better. booking['needs'] comes from the comment; room['free_at'] is an estimate."""
    n, number = booking.get("needs") or {}, room["room"]
    if room.get("blocked") or room["free_at"] >= UNKNOWN:
        return NEVER
    if SIZE[room["type"]] < SIZE.get(booking["room_type"], 0):
        return NEVER
    if booking.get("step_free") and room["floor"] != 1:
        return NEVER
    c = 0
    # Comment wishes: a very high price, but a wrong floor still beats no room at all.
    floor1 = booking.get("step_free") or n.get("ground_floor")
    c += 4000 * bool(n.get("ground_floor") and room["floor"] != 1)
    if not floor1:
        c += 3000 * bool(n.get("min_floor") and room["floor"] < n["min_floor"])
        c += 3000 * bool(n.get("max_floor") and room["floor"] > n["max_floor"])
    c += 3000 * bool(n.get("min_type") and SIZE[room["type"]] < SIZE[n["min_type"]])
    c += 3000 * bool(n.get("only_rooms") and number not in n["only_rooms"])
    c += 3000 * (number in (n.get("avoid_rooms") or []))
    # Not ready in time: the guest waits, and leaves after 30 minutes.
    arrival = max(booking["arrival"], now)
    late = room["free_at"] - arrival
    c += 6000 if late > 25 else 40 * late if late > 0 else 30 if late > -30 else 0
    # Do not waste big rooms or the few ground-floor rooms, and do not change plans for nothing.
    wanted = max(SIZE.get(booking["room_type"], 0), SIZE.get(n.get("min_type"), 0))
    c += 15 * max(0, SIZE[room["type"]] - wanted)
    c += 8 * bool(room["floor"] == 1 and not floor1)
    c += 200 * bool(room.get("needs_repair"))
    c -= 5 * (booking.get("assigned") == number)
    return c


def plan(bookings, rooms, now):
    """Best overall matching (Hungarian algorithm). Returns {booking_id: room number}."""
    if not bookings or not rooms:
        return {}
    grid = np.array([[cost(b, r, now) for r in rooms] for b in bookings], dtype=float)
    return {bookings[i]["booking_id"]: rooms[j]["room"]
            for i, j in zip(*linear_sum_assignment(grid)) if grid[i, j] < NEVER}
