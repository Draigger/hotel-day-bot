import pytest

import brain
from bot import Hotel
from planner import minutes, plan


def room(n, free_at=0, **kw):
    kind = {1: "single", 2: "single", 3: "double", 4: "double", 5: "family"}[n % 100]
    return {"room": n, "floor": n // 100, "type": kind, "free_at": free_at, **kw}


def guest(bid="B1", kind="single", arrival=900, **kw):
    return {"booking_id": bid, "room_type": kind, "arrival": arrival, "needs": {}, **kw}


ALL = [room(f * 100 + n) for f in range(1, 5) for n in range(1, 6)]


@pytest.mark.parametrize("text,want", [("18:05", 1085), ("7:25pm", 1165), ("2:05pm", 845), ("12:10am", 10),
                                       ("12pm", 720), ("2026-12-26T14:05:00", 845), ("", None), (None, None)])
def test_minutes(text, want):
    assert minutes(text) == want


def test_smallest_room_that_fits():
    assert plan([guest(kind="double")], ALL, 600)["B1"] % 100 in (3, 4)


def test_step_free_is_always_floor_one():
    assert plan([guest(step_free=True)], ALL, 600)["B1"] in (101, 102)
    assert plan([guest(step_free=True)], [room(201)], 600) == {}


def test_never_a_smaller_room():
    assert plan([guest(kind="family")], [room(101), room(103)], 600) == {}


def test_comment_floor_and_size():
    assert plan([guest(needs={"max_floor": 2})], [room(301), room(205)], 600)["B1"] == 205
    assert plan([guest(needs={"min_type": "double"})], [room(101), room(203)], 600)["B1"] == 203


def test_blocked_and_unready_rooms_are_avoided():
    assert plan([guest()], [room(201, blocked=True), room(305)], 600)["B1"] == 305
    assert plan([guest(arrival=610)], [room(201, free_at=700), room(405)], 600)["B1"] == 405


def test_two_guests_never_share_and_step_free_wins_ground_floor():
    p = plan([guest("A"), guest("B", step_free=True)], [room(101), room(201)], 600)
    assert p == {"A": 201, "B": 101}


class FakeApi:
    def __init__(self):
        self.posts = []

    def post(self, path, **body):
        self.posts.append((path, body))
        return {"ok": True, "hotel_time": "10:00"}


class Readers:
    read_comment = staticmethod(brain.rule_needs)
    read_message = staticmethod(brain.rule_message)


@pytest.fixture
def hotel():
    h = Hotel(FakeApi(), Readers)
    h.now = 600
    h.rooms = {r["room"]: {**r, "occupied_by": None, "clean": True, "cleaner_inside": False} for r in ALL}
    return h


def created(bid="B1", **kw):
    return {"booking_id": bid, "room_type": "single", "status": "expected", "comment": "", "arrival_time": "10:30", **kw}


def test_cancellation_before_creation(hotel):
    hotel.on_event("booking.cancelled", {"booking_id": "B1"}, 590)
    hotel.on_event("booking.created", created(), 580)
    assert hotel.to_place() == []


def test_old_report_does_not_undo_a_change(hotel):
    hotel.set_fields("B1", created(), 480)
    hotel.on_event("booking.changed", {"booking_id": "B1", "changes": {"room_type": "family"}}, 590)
    hotel.set_fields("B1", created(), 540)
    assert hotel.bookings["B1"]["room_type"] == "family"


def test_assigns_once(hotel):
    hotel.on_event("booking.created", created(), 590)
    hotel.give_rooms()
    hotel.give_rooms()
    assert len(hotel.api.posts) == 1


def test_never_cleans_an_occupied_room(hotel):
    hotel.rooms[201].update(clean=False, occupied_by="B9")
    hotel.rooms[202].update(clean=False)
    hotel.clean_rooms()
    assert hotel.api.posts == [("/clean", {"room": 202})]


def test_guests_leave_a_blocked_room(hotel):
    hotel.set_fields("B1", created(status="in_house"), 590)
    hotel.rooms[201]["occupied_by"] = "B1"
    hotel.blocks.append({"rooms": [201, 202], "from": 0, "until": 1440, "evacuate": True})
    hotel.read_rooms = lambda: None
    hotel.give_rooms()
    assert hotel.api.posts[0][1]["room"] not in (201, 202)


@pytest.mark.parametrize("text,escalate", [("I want my money back", True), ("Sparks from the socket", True),
                                           ("What time is breakfast?", False), ("The tap is leaking", False)])
def test_escalation(hotel, text, escalate):
    hotel.messages["M1"] = {"message_id": "M1", "at": 600, "done": False, "answer": brain.rule_message(text)}
    hotel.answer_guests()
    assert hotel.api.posts[0][1]["escalate"] is escalate


def test_refund_promises_are_caught():
    assert brain.PROMISE.search("We will refund you tonight.")
    assert not brain.PROMISE.search("A manager will review your request.")


def test_be_ready_for_the_earlier_arrival(hotel):
    hotel.set_fields("B1", created(arrival_time="14:35"), 590)
    hotel.bookings["B1"]["said_arrival"] = 1380
    assert hotel.arrival(hotel.bookings["B1"]) == 875


def test_duplicate_events_count_once(hotel):
    e = {"event_id": "E1", "type": "message.received", "occurred_at": "10:00",
         "data": {"message_id": "M1", "booking_id": "B1", "text": "Hello?"}}
    hotel.get = lambda path: {"events": [e, e] if path.endswith("=0") else [], "next": 2}
    hotel.read_events()
    assert len(hotel.messages) == 1 and len(hotel.jobs) == 1


def test_room_blocked_for_an_hour_is_planned_for_later_but_not_used_now(hotel):
    hotel.blocks.append({"rooms": [101], "from": 640, "until": 700, "evacuate": True, "clean": True})
    hotel.rooms = {101: hotel.rooms[101]}
    hotel.on_event("booking.created", created(step_free=True, arrival_time="12:10"), 590)
    hotel.now = 660
    hotel.give_rooms()
    assert hotel.wanted == {"B1": 101} and hotel.api.posts == []
    hotel.now = 701
    hotel.give_rooms()
    assert hotel.api.posts == [("/assign", {"booking_id": "B1", "room": 101})]


def test_inspection_rooms_are_cleaned_first(hotel):
    hotel.blocks.append({"rooms": [403], "from": 700, "until": 760, "evacuate": True, "clean": True})
    for n in (201, 403):
        hotel.rooms[n]["clean"] = False
    hotel.clean_rooms()
    assert hotel.api.posts[0][1]["room"] == 403


def test_broken_lift_moves_only_guests_who_need_floor_one(hotel):
    hotel.set_fields("B1", created(status="in_house", step_free=True), 590)
    hotel.set_fields("B2", created("B2", status="in_house"), 590)
    hotel.rooms[201]["occupied_by"], hotel.rooms[202]["occupied_by"] = "B1", "B2"
    hotel.give_rooms()
    assert hotel.api.posts == []
    hotel.ground_floor_only = True
    hotel.read_rooms = lambda: None
    hotel.give_rooms()
    assert [b["booking_id"] for _, b in hotel.api.posts] == ["B1"]


@pytest.mark.parametrize("until", [700, 1440])
def test_blocked_room_is_withdrawn_when_nothing_else_fits(hotel, until):
    hotel.rooms = {105: hotel.rooms[105], 205: {**hotel.rooms[205], "occupied_by": "H1"}}
    hotel.on_event("booking.created", created(room_type="family"), 590)
    hotel.give_rooms()
    hotel.blocks.append({"rooms": [105], "from": 640, "until": until, "evacuate": True})
    hotel.give_rooms()
    hotel.give_rooms()
    assert [b["room"] for _, b in hotel.api.posts] == [105, 205]


def test_only_one_cleaner_when_the_notice_says_so(hotel):
    for n in (201, 202):
        hotel.rooms[n]["clean"] = False
    hotel.cleaner_limit = (1, 0, 1440)
    hotel.clean_rooms()
    assert len(hotel.api.posts) == 1
