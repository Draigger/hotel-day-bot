"""Offline rehearsal: a pretend hotel system, one simulated day per notice. No network except Claude."""
import contextlib, io, json, random, sys
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import brain
from api import ApiError
from bot import Hotel

sys.stdout.reconfigure(encoding="utf-8")
KIND = {1: "single", 2: "single", 3: "double", 4: "double", 5: "family"}
hm = lambda m: f"{m // 60:02d}:{m % 60:02d}"


class Sim:
    def __init__(self, notice, seed):
        rnd = random.Random(seed)
        self.now, self.rooms, self.b, self.ev, self.plan = 360, {}, {}, [], []
        self.cl, self.rep, self.res, self.lost, self.moves, self.bad, self.dirt = {}, 0, {}, [], [], [], {}
        nums = [f * 100 + n for f in range(1, 5) for n in range(1, 6)]
        for n in nums:
            self.rooms[n] = dict(room=n, floor=n // 100, type=KIND[n % 100], occupied_by=None, clean=True, cleaner_inside=False)
        for i, n in enumerate(rnd.sample(nums, 15)):
            bid = f"H{i}"
            self.rooms[n]["occupied_by"] = bid
            self.b[bid] = dict(booking_id=bid, room_type=KIND[n % 100], step_free=(n < 200 and i % 2 == 0), status="in_house", room=n, comment="")
            if i < 9:
                t = rnd.randrange(510, 680); self.b[bid]["checkout_due"] = hm(t); self.plan.append((t, "out", bid))
        for i in range(8):
            t = rnd.randrange(760, 1230); bid = f"A{i}"
            self.b[bid] = dict(booking_id=bid, room_type=rnd.choice(["single", "single", "double", "double", "family"]),
                               step_free=i == 0, status="expected", room=None, comment="", arrival_time=hm(t))
            self.plan.append((t, "in", bid))
        self.plan.append((830, "notice", notice)); self.plan.sort(key=lambda p: p[0])

    def add(self, kind, **d):
        self.ev.append(dict(event_id=f"E{len(self.ev)}", type=kind, occurred_at=hm(self.now), data=d))

    def where(self, bid):
        return next((n for n, r in self.rooms.items() if r["occupied_by"] == bid), None)

    def enter(self, bid, n):
        r = self.rooms[n]
        if r["occupied_by"] or not r["clean"] or r["cleaner_inside"]:
            return False
        r["occupied_by"] = bid
        return True

    def step(self):
        self.now += 1
        for n, t in list(self.cl.items()):
            if self.now >= t:
                del self.cl[n]; self.rooms[n].update(clean=True, cleaner_inside=False); self.add("cleaning.finished", room=n)
        while self.plan and self.plan[0][0] <= self.now:
            _, k, x = self.plan.pop(0)
            if k == "notice": self.add("notice", text=x)
            elif k == "out":
                n = self.where(x); self.rooms[n].update(occupied_by=None, clean=False); self.add("guest.checked_out", booking_id=x, room=n)
            else:
                self.add("guest.arrived", booking_id=x); self.b[x]["at"] = self.now
        for bid, b in self.b.items():
            if "at" in b and not b.get("in"):
                if bid in self.res and self.enter(bid, self.res[bid]): b["in"] = self.now
                elif self.now - b["at"] > 30: b["in"] = -1; self.lost.append(bid)
        for n, r in self.rooms.items():
            self.dirt[n] = 0 if r["clean"] else self.dirt.get(n, 0) + 1
            if self.dirt[n] == 241: self.bad.append(f"{n} dirty over 4h")

    def get(self, path):
        out = dict(hotel_time=hm(self.now))
        if "events" in path:
            a = int(path.split("=")[1]); return dict(out, events=self.ev[a:a + 50], next=min(len(self.ev), a + 50))
        if path == "/rooms": return dict(out, rooms=[dict(r) for r in self.rooms.values()])
        return dict(out, report_time=hm(self.now // 60 * 60), page=1, pages=1, bookings=[{k: v for k, v in b.items() if k not in ("at", "in")} for b in self.b.values()])

    def post(self, path, **k):
        r = self.rooms.get(k.get("room"))
        if path == "/assign":
            bid = k["booking_id"]; old = self.where(bid)
            if old:
                if self.enter(bid, k["room"]): self.rooms[old].update(occupied_by=None, clean=False); self.moves.append((hm(self.now), bid, old, k["room"]))
                else: self.bad.append(f"moved {bid} into unusable {k['room']}")
            self.res[bid] = k["room"]
        elif path == "/clean":
            if r["occupied_by"]: self.bad.append(f"cleaner sent into occupied {k['room']}")
            if len(self.cl) >= 2: raise ApiError(409, {"error": f"No cleaner is free until {hm(min(self.cl.values()))}."})
            self.cl[k["room"]] = self.now + 30; r["cleaner_inside"] = True
        elif path == "/repair":
            if self.now < self.rep: raise ApiError(409, {"error": f"The repair person is busy until {hm(self.rep)}."})
            self.rep = self.now + 45
        return dict(ok=True, hotel_time=hm(self.now))


class Now:                                   # runs "background" reading at once
    def submit(self, f, x):
        fut = Future(); fut.set_result(f(x)); return fut


CASES = {   # notice -> (rooms that must be empty, from, until, must they be clean)
 "Pipe burst": ("A pipe has burst on floor 3. All rooms on floor 3 must be empty by 15:30 and cannot be used for the rest of the day.", range(301, 306), 930, 1320, False),
 "Power cut": ("The electrician must switch off the power to rooms 201, 202 and 203 from 16:00 to 18:00. Nobody can be in those rooms during that time.", (201, 202, 203), 960, 1080, False),
 "Pest control": ("Pest control will treat rooms 104 and 304 at 15:45. They must be empty by then and nobody, including staff, may enter until 19:00.", (104, 304), 945, 1140, False),
 "Lift broken": ("The lift has broken down and will not be fixed today. Any guest who cannot use the stairs must have a room on floor 1 by 16:00.", (), 960, 1320, False),
 "Cleaner sick": ("One of our two cleaners has gone home ill. From 14:00 only one cleaner can work for the rest of the day.", (), 840, 1320, False),
 "VIP": ("The owner is visiting at 17:00 and wants to see rooms 105, 205 and 405. Please have them empty and clean by 17:00 until 18:00.", (105, 205, 405), 1020, 1080, True),
}


def rehearse(name, answer, seed):
    text, rooms, start, until, clean = CASES[name]
    sim, late, two, answers = Sim(text, seed), set(), 0, dict(answer)

    class Readers:
        read_comment = staticmethod(brain.rule_needs)
        read_message = staticmethod(brain.rule_message)
        read_notice = staticmethod(lambda t: answers)
    h = Hotel(sim, Readers); h.pool = Now(); log = io.StringIO()
    with contextlib.redirect_stdout(log):
        while sim.now < 1319:
            sim.step(); h.tick()
            if start <= sim.now < until:
                late |= {n for n in rooms if sim.rooms[n]["occupied_by"] or (clean and not sim.rooms[n]["clean"])}
            if name == "Cleaner sick" and sim.now > 875 and len(sim.cl) > 1: two += 1
    bugs = [l for l in log.getvalue().splitlines() if "BUG" in l]
    Path(f"logs/sim_{name.replace(' ', '_')}_{seed}.txt").write_text(log.getvalue(), encoding="utf-8")
    return dict(case=name, seed=seed, not_ready=sorted(late), lost=sim.lost, rule_breaks=sim.bad, two_cleaners=two, moves=len(sim.moves), bugs=bugs[:2])


if __name__ == "__main__":
    Path("logs").mkdir(exist_ok=True)
    with ThreadPoolExecutor(3) as p:
        read = dict(zip(CASES, p.map(lambda c: brain.read_notice(c[0]), CASES.values())))
    for k, v in read.items(): print(k, "->", json.dumps(v, ensure_ascii=False))
    for name in CASES:
        for seed in range(3): print(rehearse(name, read[name], seed), flush=True)
