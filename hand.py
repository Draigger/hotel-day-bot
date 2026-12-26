"""Do one thing by hand while the bot runs.
  python hand.py assign B123 204 | clean 204 | repair 204 | rooms | get /bookings?page=2"""
import json
import sys

from api import ApiError, HotelApi

api, (what, *args) = HotelApi("logs/hand.jsonl", per_second=1), sys.argv[1:]
try:
    if what == "assign":
        print(api.post("/assign", booking_id=args[0], room=int(args[1])))
    elif what in ("clean", "repair"):
        print(api.post("/" + what, room=int(args[0])))
    elif what == "rooms":
        a = api.get("/rooms")
        print(a["hotel_time"])
        for r in a["rooms"]:
            print(r["room"], r["type"], r["occupied_by"] or "-", "clean" if r["clean"] else "DIRTY",
                  "cleaner inside" if r["cleaner_inside"] else "")
    elif what == "get":
        print(json.dumps(api.get(args[0]), indent=1, ensure_ascii=False))
except ApiError as e:
    print("refused:", e)
