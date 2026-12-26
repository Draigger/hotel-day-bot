"""Runs the hotel for one day.   python bot.py logs/run.jsonl"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import brain
from api import ApiError, HotelApi
from planner import UNKNOWN, minutes, plan

LEAD = 90            # give a guest their room this many hotel minutes before they arrive
CLEAN_MIN = 30
OVERRIDES = Path(__file__).with_name("overrides.json")   # lets a human steer the bot during the day


class Hotel:
    def __init__(self, api, readers=brain):
        self.api, self.readers = api, readers
        self.pool = ThreadPoolExecutor(5)
        self.now, self.cursor = 360, 0
        self.seen, self.bookings, self.field_time = set(), {}, {}
        self.cancelled, self.arrived, self.left = set(), {}, {}
        self.rooms, self.dirty_since = {}, {}
        self.messages, self.repairs, self.notices = {}, {}, {}
        self.jobs = []                    # (future, callback) for text being read
        self.comment_read = {}            # booking_id -> comment text already sent to the reader
        self.unread = set()               # bookings whose comment is still being read
        self.report_time = None
        self.repair_busy = self.clean_busy = 0
        self.blocks, self.manual, self.ground_floor_only = [], {}, False
        self.cleaner_limit = None         # (how many, from, until) when a notice says so

    def say(self, *a):
        print(f"{self.now // 60:02d}:{self.now % 60:02d}", *a, flush=True)

    def tick_time(self, answer):
        self.now = max(self.now, minutes(answer.get("hotel_time")) or 0)

    def get(self, path):
        a = self.api.get(path)
        self.tick_time(a)
        return a

    def act(self, path, **body):
        """POST an action. True = accepted; otherwise the error (status 0/5xx = unknown outcome)."""
        try:
            self.tick_time(self.api.post(path, **body))
            return True
        except ApiError as e:
            self.say("  ! refused", path, body, e)
            return e

    # ---------- learning what is going on ----------
    def set_fields(self, bid, fields, t):
        """Newest information wins, whatever order it reaches us in."""
        b = self.bookings.setdefault(bid, {"booking_id": bid, "room_type": "single", "comment": "", "needs": {}})
        for k, v in fields.items():
            if k == "booking_id" or t < self.field_time.get((bid, k), -1):
                continue
            if isinstance(v, dict):
                v = v.get("to", v.get("new", v))
            self.field_time[bid, k], b[k] = t, v
        text = (b.get("comment") or "").strip()
        if text and self.comment_read.get(bid) != text:
            self.comment_read[bid] = text
            self.unread.add(bid)
            self.later(self.readers.read_comment, text, lambda n: self.got_needs(b, text, n))

    def later(self, fn, text, callback):
        self.jobs.append((self.pool.submit(fn, text), callback))

    def got_needs(self, b, text, needs):
        b["needs"] = needs
        self.unread.discard(b["booking_id"])
        self.say("comment", b["booking_id"], repr(text), "->", {k: v for k, v in needs.items() if v})

    def read_report(self):
        for _ in range(3):
            first = self.get("/bookings")
            if first["report_time"] == self.report_time:
                return
            pages = [first] + [self.get(f"/bookings?page={p}") for p in range(2, first.get("pages", 1) + 1)]
            if len({p["report_time"] for p in pages}) == 1:
                break            # otherwise it was refreshed while we were reading: start again
        self.report_time = first["report_time"]
        t = minutes(self.report_time)
        for page in pages:
            for b in page["bookings"]:
                self.set_fields(b["booking_id"], b, t)

    def read_events(self):
        while True:
            a = self.get(f"/events?after={self.cursor}")
            for e in a["events"]:
                if e["event_id"] not in self.seen:
                    self.seen.add(e["event_id"])
                    self.on_event(e["type"], e["data"], minutes(e["occurred_at"]) or self.now)
            if not a["events"] or a["next"] == self.cursor:
                return
            self.cursor = a["next"]

    def on_event(self, kind, d, t):
        bid = d.get("booking_id")
        if kind not in ("cleaning.finished", "message.received"):
            self.say("event", kind, json.dumps(d, ensure_ascii=False))
        if kind == "booking.created":
            self.set_fields(bid, d, t)
        elif kind == "booking.changed":
            changes = d.get("changes") or d.get("changed") or {k: v for k, v in d.items() if k != "booking_id"}
            self.set_fields(bid, changes, t)
        elif kind == "booking.cancelled":
            self.cancelled.add(bid)
        elif kind == "guest.arrived":
            self.arrived[bid] = t
        elif kind == "guest.checked_out":
            self.left[bid] = t
        elif kind == "message.received":
            m = self.messages.setdefault(d["message_id"], {**d, "at": t, "done": False})
            self.later(self.readers.read_message, d["text"], lambda a: self.got_message(m, a))
        elif kind == "repair.finished":
            self.repairs.pop(d["room"], None)
        elif kind == "notice":
            text = d.get("text", json.dumps(d))
            self.say("*** NOTICE ***", text)
            self.later(self.readers.read_notice, text, lambda a: self.got_notice(text, a))

    def got_message(self, m, a):
        m["answer"] = a
        self.say("message", m["message_id"], repr(m["text"]), "->", a["topics"], a["source"])
        b = self.bookings.get(m["booking_id"], {})
        if a["repair"]:
            room = self.room_of(m["booking_id"])
            if room:
                self.repairs.setdefault(room, {"at": m["at"], "urgent": "safety" in a["topics"], "sent": None})
            else:
                self.say("  ! repair wanted but the guest has no room yet")
        if b and m["booking_id"] not in self.staying():
            if a["arrival_time"] and minutes(a["arrival_time"]):
                b["said_arrival"] = minutes(a["arrival_time"])
            if a["room_needs_changed"]:
                old = b.get("needs") or {}
                b["needs"] = {**old, **{k: v for k, v in a["needs"].items() if v}}

    def got_notice(self, text, a):
        self.notices[text] = a
        self.say("*** NOTICE READ ***", json.dumps(a, ensure_ascii=False))
        if a.get("blocked_rooms"):
            self.blocks.append({"rooms": a["blocked_rooms"], "from": minutes(a.get("blocked_from")) or 0,
                                "until": minutes(a.get("blocked_until")) or 1440, "evacuate": a.get("move_guests_out"),
                                "deadline": minutes(a.get("deadline")) or minutes(a.get("blocked_from")),
                                "keep_out": a.get("keep_everyone_out") is True,
                                "clean": bool(a.get("clean_rooms"))})
        if a.get("max_cleaners") in (0, 1):
            self.cleaner_limit = (a["max_cleaners"], minutes(a.get("cleaners_from")) or 0,
                                  minutes(a.get("cleaners_until")) or 1440)
        self.ground_floor_only = self.ground_floor_only or a.get("stairs_guests_to_floor_1") is True
        if a.get("other_actions"):
            self.say("*** A HUMAN SHOULD CHECK ***", a["other_actions"])
        for r in a.get("repair_rooms", []):
            self.repairs.setdefault(r, {"at": self.now, "urgent": True, "sent": None})

    def read_overrides(self):
        try:
            self.manual = json.loads(OVERRIDES.read_text(encoding="utf-8")) if OVERRIDES.exists() else {}
        except ValueError as e:
            self.say("  ! overrides.json is not valid JSON:", e)

    # ---------- facts derived from what we know ----------
    def staying(self):
        return {r["occupied_by"]: n for n, r in self.rooms.items() if r["occupied_by"]}

    def room_of(self, bid):
        return self.staying().get(bid)

    def active_blocks(self):
        """Blocks from notices, plus any a human added in overrides.json (which can also replace them)."""
        own = [] if self.manual.get("ignore_notices") else self.blocks
        extra = [{**b, "from": minutes(b.get("from")) or 0, "until": minutes(b.get("until")) or 1440}
                 for b in self.manual.get("blocks", [])]
        return [b for b in own + extra if b["until"] > self.now]

    def blocked_until(self, number):
        return max((b["until"] for b in self.active_blocks() if number in b["rooms"]), default=0)

    def must_move(self, bid, room):
        """Staying guests only move for a real reason: their room is blocked, or a notice says
        that everyone who cannot use stairs must be on floor 1."""
        if any(b.get("evacuate") and room in b["rooms"] for b in self.active_blocks()):
            return True
        b = self.bookings.get(bid, {})
        stairs = b.get("step_free") or (b.get("needs") or {}).get("ground_floor")
        return bool(self.ground_floor_only and stairs and room // 100 != 1)

    def arrival(self, b):
        if b["booking_id"] in self.arrived:
            return self.arrived[b["booking_id"]]
        # Guests who write "I'll be late" do not always come late: be ready for the earlier time.
        times = [t for t in (b.get("said_arrival"), minutes(b.get("arrival_time"))) if t]
        return min(times, default=1320)

    def to_place(self):
        """Guests who still need a room, plus guests who must leave a blocked room."""
        staying, out = self.staying(), []
        for bid, b in self.bookings.items():
            if bid in self.cancelled or bid in self.left or b.get("status") in ("cancelled", "checked_out", "no_show"):
                continue
            if bid in staying:
                due = minutes(b.get("checkout_due"))
                if self.must_move(bid, staying[bid]) and not (due and due <= self.now + 20):
                    ends = [x["deadline"] for x in self.active_blocks() if x.get("deadline")]
                    out.append({**b, "arrival": max(self.now, min(ends, default=0) - 45), "moving": True})
                continue
            if bid in self.arrived and self.now - self.arrived[bid] > 35:
                continue                                     # gave up and left
            if bid not in self.arrived and b.get("status", "expected") != "expected":
                continue
            out.append({**b, "arrival": self.arrival(b)})
        return out

    def room_view(self):
        view, queue = [], 0
        for n, r in sorted(self.rooms.items()):
            if r["occupied_by"]:
                due = minutes(self.bookings.get(r["occupied_by"], {}).get("checkout_due"))
                free = max(due, self.now) + CLEAN_MIN + 30 if due else UNKNOWN
            elif r["cleaner_inside"]:
                free = self.dirty_since.get(("ready", n), self.now + CLEAN_MIN)
            elif not r["clean"]:
                free = max(self.now, self.clean_busy) + CLEAN_MIN * (1 + queue // 2)
                queue += 1
            else:
                free = self.now
            until = self.blocked_until(n)                # a room blocked for an hour is usable again afterwards
            view.append({**r, "free_at": max(free, until), "blocked": until >= 1320, "needs_repair": n in self.repairs})
        return view

    # ---------- doing things ----------
    def give_rooms(self):
        guests, moved = self.to_place(), False
        wanted = plan(guests, self.room_view(), self.now)
        wanted.update({k: v for k, v in self.manual.get("rooms", {}).items() if k in {g["booking_id"] for g in guests}})
        for g in sorted(guests, key=lambda g: g["arrival"]):
            bid, n = g["booking_id"], wanted.get(g["booking_id"])
            here = bid in self.arrived or g.get("moving")
            held = self.bookings[bid].get("assigned")
            if n in (None, held) and self.blocked_until(held or 0) > g["arrival"] + 25:
                self.withdraw(self.bookings[bid])
            if n is None:
                if here or g["arrival"] - self.now < 60:
                    self.say("  ! NO ROOM for", bid, g["room_type"], g.get("needs"))
                continue
            r = self.rooms[n]
            ready = (not r["occupied_by"] and r["clean"] and not r["cleaner_inside"]
                     and not self.blocked_until(n) and (here or bid not in self.unread))
            if not ready or (not here and g["arrival"] - self.now > LEAD):
                continue
            b = self.bookings[bid]
            retry = here and self.now - b.get("assigned_at", 0) > 6     # accepted, but they are not in the room
            if b.get("assigned") == n and not retry:
                continue
            if self.act("/assign", booking_id=bid, room=n) is True:
                b["assigned"], b["assigned_at"] = n, self.now
                self.say("MOVED" if g.get("moving") else "assigned", bid, g["room_type"], "->", n,
                         {k: v for k, v in (g.get("needs") or {}).items() if v})
                moved = moved or bool(g.get("moving"))
        self.wanted = wanted
        if moved:
            self.read_rooms()        # the rooms they left are dirty now, and may be urgent

    def withdraw(self, b):
        """A notice blocked the room we had promised and nothing else fits. The API cannot cancel an
        assignment, so point it at an occupied room: the guest then waits instead of entering the blocked one."""
        full = [n for n, r in self.rooms.items() if r["occupied_by"] and not self.blocked_until(n)]
        if b["booking_id"] not in self.staying() and self.blocked_until(b.get("assigned") or 0) and full:
            if self.act("/assign", booking_id=b["booking_id"], room=full[0]) is True:
                self.say("  ! withdrew blocked room", b["assigned"], "from", b["booking_id"])
                b["assigned"] = None

    def clean_rooms(self):
        for n, r in self.rooms.items():
            if r["clean"]:
                self.dirty_since.pop(n, None)
            else:
                self.dirty_since.setdefault(n, self.now)
        if self.now < self.clean_busy:
            return
        limit = self.cleaner_limit
        if limit and limit[1] <= self.now < limit[2] and sum(r["cleaner_inside"] for r in self.rooms.values()) >= limit[0]:
            return
        staying = self.staying()          # a guest who has to move out needs their next room now
        needed = {n: self.now if b in staying else self.arrival(self.bookings[b])
                  for b, n in getattr(self, "wanted", {}).items()}
        for b in self.active_blocks():                # e.g. an inspection: must be clean when the block starts
            if b.get("clean"):
                needed.update({n: self.now for n in b["rooms"]})
        todo = [n for n, r in self.rooms.items() if not r["clean"] and not r["occupied_by"] and not r["cleaner_inside"]
                and not any(n in b["rooms"] and b["from"] <= self.now < b["until"] and b.get("keep_out")
                            for b in self.active_blocks())]
        # Rooms somebody needs within two hours first, then the one that has been dirty longest.
        todo.sort(key=lambda n: (needed.get(n, 9999) if needed.get(n, 9999) < self.now + 120 else 9999, self.dirty_since[n]))
        for n in todo:
            if limit and limit[1] <= self.now < limit[2] and sum(r["cleaner_inside"] for r in self.rooms.values()) >= limit[0]:
                return
            result = self.act("/clean", room=n)
            if result is True:
                self.rooms[n]["cleaner_inside"] = True
                self.dirty_since["ready", n] = self.now + CLEAN_MIN
                self.say("cleaning", n)
            elif isinstance(result, ApiError) and "free until" in str(result):
                self.clean_busy = minutes(str(result).split("until ")[1][:5]) or self.now + 5
                return

    def send_repair(self):
        if self.now < self.repair_busy:
            return
        waiting = [(not j["urgent"], j["at"], n) for n, j in self.repairs.items()
                   if j["sent"] is None or self.now - j["sent"] > 60]
        if waiting:
            n = min(waiting)[2]
            result = self.act("/repair", room=n)
            if result is True:
                self.repairs[n]["sent"], self.repair_busy = self.now, self.now + 45
                self.say("repair person to", n)
            elif "busy until" in str(result):
                self.repair_busy = minutes(str(result).split("until ")[1][:5]) or self.now + 5

    def answer_guests(self):
        for m in self.messages.values():
            a = m.get("answer")
            if not a or m["done"]:
                continue
            # The rule is fixed in code, not left to the model: only these two go to a manager.
            escalate = "refund" in a["topics"] or "safety" in a["topics"]
            result = self.act("/reply", message_id=m["message_id"], text=a["reply"], topics=a["topics"], escalate=escalate)
            m["done"] = result is True or "already has a reply" in str(result)
            if result is True:
                self.say("replied", m["message_id"], "after", self.now - m["at"], "min, escalate =", escalate)

    def collect_reading(self):
        done = [j for j in self.jobs if j[0].done()]
        self.jobs = [j for j in self.jobs if not j[0].done()]
        for future, callback in done:
            callback(future.result())

    def tick(self):
        """Each step stands alone: if one fails, the others still run."""
        self.read_overrides()
        for step in (self.read_events, self.read_rooms, self.collect_reading, self.answer_guests, self.send_repair,
                     self.maybe_report, self.give_rooms, self.clean_rooms):
            try:
                step()
            except ApiError as e:
                if e.status == 410 or "No hotel day" in str(e):
                    raise
                self.say("  !", step.__name__, e)
            except Exception as e:
                self.say("  ! BUG in", step.__name__, repr(e))

    def read_rooms(self):
        self.rooms = {r["room"]: r for r in self.get("/rooms")["rooms"]}

    def maybe_report(self):
        if self.report_time is None or self.now >= minutes(self.report_time) + 60:
            self.read_report()


def main():
    api = HotelApi(sys.argv[1])
    print("waiting for the day to start...", flush=True)
    while True:
        try:
            if not api.get("/status").get("finished"):
                break                    # otherwise yesterday is still showing: keep waiting
        except ApiError as e:
            if e.status not in (0, 409, 410, 429) and e.status < 500:
                raise
            time.sleep(1.5)
    hotel, checked = Hotel(api), 0
    while True:
        try:
            hotel.tick()
            if time.time() - checked > 15:
                checked = time.time()
                if hotel.get("/status").get("finished"):
                    break
        except ApiError as e:
            hotel.say("day over?", e)
            if e.status in (409, 410):
                break
        time.sleep(0.4)
    hotel.say("DAY FINISHED")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
