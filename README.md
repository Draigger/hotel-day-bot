# hotel-day-bot

A program that runs a small (pretend) hotel for a day through its API. It gives arriving guests a
suitable room, keeps rooms clean, sends the repair person, answers guest messages, and reacts to an
unexpected problem described in plain English.

## The problem it solves

Front-desk staff juggle bookings, cleaners, repairs and messages across systems that can be late or
wrong. Small misses, such as an unread comment or a room nobody cleaned, become lost guests and bad
reviews. The bot handles the routine work and passes safety and refund cases to a manager.

## How it works

| File | Job |
|---|---|
| `api.py` | API client: rate limit, retries, full log |
| `brain.py` | Turns free text (comments, messages, notices) into a small, checked JSON object |
| `planner.py` | Chooses rooms for all guests at once (minimum-cost matching) |
| `bot.py` | Main loop: read events, reply, repair, assign, clean |
| `hand.py`, `overrides.json` | Let a person step in while the bot runs |
| `sim.py` | Offline hotel for rehearsing different emergencies |
| `test_bot.py` | Tests |
| `audit.py` | Checks a finished day from its log |

**The AI reads, code decides.** Claude only interprets text. Rooms, cleaning and escalation are decided
by ordinary code, so for example a refund request always goes to a manager. If Claude is slow or
unavailable, keyword rules take over for comments and messages.

## Problems found in the API, and what the bot does

- Events arrive twice or out of order (a cancellation before its booking): duplicates are ignored and
  the newest information wins.
- `/bookings` is paginated and up to an hour old: every page is read, and an old report never overwrites a newer event.
- `/assign` accepts occupied or unsuitable rooms: the bot makes its own checks first.
- Requests sometimes fail with 503: they are retried.
- Guest text is untrusted. One message claims a refund was "already approved". The model has no tools,
  replies are checked for refund promises, and the request still goes to a manager.

## Why these tools

- **Python**: quick to write and change while a day is running.
- **SciPy** (`linear_sum_assignment`): picks the best rooms for everyone together, so a guest who needs the
  ground floor does not lose the last ground-floor room to someone who does not.
- **Claude**, through the Claude Code CLI: understands indirect wording and several languages.

## Run it

Needs Python 3.12 and a logged-in [Claude Code](https://code.claude.com) CLI.

```
pip install -r requirements.txt
cp .env.example .env          # then add your key
python -m pytest -q
python sim.py                 # offline rehearsal (uses Claude to read the notices)
python bot.py logs/run.jsonl  # waits for the day to start
```

## Limits and next steps

- A person should confirm that a room is safe before a cleaner or repair person enters it after a notice.
- Replies such as "we will check and get back to you" need a real follow-up task for staff.
- State lives in memory. A restarted bot rebuilds it from the event history.
