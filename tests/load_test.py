"""Load test for the SHMAS allocation workflow.

WARNING: drops and recreates every SHMAS table. Use a separate, empty test database,
never the one behind the live app:

    TEST_DATABASE_URL="postgresql://..." python load_test.py

The AI is replaced by fixed random triage results (seed 42), so this measures
bed/doctor allocation and the waiting queue, not the quality of the AI's triage.
"""
import json, os, random, sys, threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

url = os.environ.get("TEST_DATABASE_URL") or sys.exit("Set TEST_DATABASE_URL to an empty test database.")
os.environ.update(DATABASE_URL=url, GROQ_API_KEY="unused", LOG_LEVEL="ERROR")
here = Path(__file__).resolve().parent
code = Path(os.environ.get("SHMAS_DIR") or next(p for p in (here / "shmas", here.parent / "shmas") if p.exists()))
sys.path.insert(0, str(code))

import langchain_groq
case = threading.local()

class FixedTriage:
    def __init__(self, **kwargs): pass
    def invoke(self, messages):
        mood = "chosen_mood" in messages[0].content
        reply = {"mood": "calm"} if mood else {"triage_level": case.level, "department": case.dept}
        return type("Reply", (), {"content": json.dumps(reply)})

langchain_groq.ChatGroq = FixedTriage
import agents, smart_hospital

def sql(query):
    with agents.db_transaction() as cur:
        cur.execute(query)
        return cur.fetchall() if cur.description else None

def reset():
    for name in ("hospitals_db.sql", "seed_data.sql"):
        sql((code / name).read_text())

def admit(patient):
    i, case.level, case.dept = patient
    vitals = {"blood_pressure": {"systolic": 120, "diastolic": 80}, "heart_rate": 80}
    out = smart_hospital.run_patient_flow(f"Patient {i}", vitals, f"p{i}@example.com", "Other", 30, ["test"], 1)
    return out["status"]["ConflictResolver"]

def finish_visits():
    sql("UPDATE doctors SET busy_till = CURRENT_TIMESTAMP - INTERVAL '1 second' WHERE is_busy")
    agents.get_doctor_status()

def double_bookings():
    return sum(sql(f"SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) n FROM ongoing_cases "
                   f"WHERE {col} IS NOT NULL GROUP BY {col}) t")[0][0] for col in ("doctor_id", "room_number"))

N, WORKERS = 200, 20
rng = random.Random(42)
patients = [(i, rng.randint(1, 5), rng.choice(agents.DEPARTMENTS)) for i in range(N)]

reset()
results = Counter()
for p in patients:
    results[admit(p)] += 1
    finish_visits()
print(f"Steady load: {N} patients one after another -> {dict(results)}")

reset()
with ThreadPoolExecutor(WORKERS) as pool:
    results = Counter(pool.map(admit, patients))
clashes = double_bookings()
print(f"Burst: {N} patients, {WORKERS} at once -> {dict(results)}")
waiting = sql("SELECT COUNT(*) FROM queue")[0][0]
start = waiting
for _ in range(200):
    if not waiting: break
    finish_visits()
    clashes += double_bookings()
    waiting = sql("SELECT COUNT(*) FROM queue")[0][0]
print(f"Waiting queue: {start} queued, {start - waiting} later admitted, {waiting} still waiting")
print(f"Double-booked doctors or beds: {clashes}")
