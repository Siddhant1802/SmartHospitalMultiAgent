"""Measures who waits longest during a simulated rush, and whether failed AI calls can be retried.

WARNING: drops and recreates every SHMAS table. Use a separate, empty test database,
never the one behind the live app:

    TEST_DATABASE_URL="postgresql://..." python tests/queue_test.py

Patients are synthetic and the AI is replaced by preset severity levels, so this measures
the waiting queue, not the AI. One tick is one simulated minute.
"""
import json, os, random, sys
from pathlib import Path
from statistics import mean

url = os.environ.get("TEST_DATABASE_URL") or sys.exit("Set TEST_DATABASE_URL to an empty test database.")
os.environ.update(DATABASE_URL=url, GROQ_API_KEY="unused", LOG_LEVEL="CRITICAL")
code = Path(os.environ.get("SHMAS_DIR") or Path(__file__).resolve().parent.parent / "shmas")
sys.path.insert(0, str(code))
import langchain_groq
now = {}

class PresetTriage:
    def __init__(self, **kwargs): pass
    def invoke(self, messages):
        if now.get("down"): raise ConnectionError("AI service unavailable")
        mood = "chosen_mood" in messages[0].content
        reply = {"mood": "calm"} if mood else {"triage_level": now["level"], "department": now["dept"]}
        return type("Reply", (), {"content": json.dumps(reply)})

langchain_groq.ChatGroq = PresetTriage
import agents, smart_hospital

def sql(query, args=None):
    with agents.db_transaction() as cur:
        cur.execute(query, args)
        return cur.fetchall() if cur.description else None

def reset():
    for name in ("hospitals_db.sql", "seed_data.sql"):
        sql((code / name).read_text())

def old_score(self):
    age = 8 if self.age >= 50 else 5 if self.age < 15 else 0
    hr, bp = self.vitals["heart_rate"], self.vitals["blood_pressure"]
    s, d = bp["systolic"], bp["diastolic"]
    vitals = max(hr - 100, 60 - hr, 0) + (abs(s - 120) if s > 140 or s < 90 else 0) + (abs(d - 80) if d > 90 or d < 60 else 0)
    self.priority_score = round((self.triage_level or 0) * 10 + age + vitals * 0.7 + self.symptom_duration * 0.2, 1)

def arrival_order(self):
    self.priority_score = 0.0

POLICIES = {"First come, first served": arrival_order, "Old scoring": old_score,
            "Current scoring": agents.Patient.calculate_priority}
MIX = {5: 5, 4: 15, 3: 35, 2: 30, 1: 15}                                             # % of arrivals
HOURS = {5: (0, 6), 4: (0, 24), 3: (1, 72), 2: (12, 336), 1: (24, 720)}               # symptom duration
HEART = {5: (115, 160), 4: (95, 130), 3: (80, 110), 2: (65, 95), 1: (60, 90)}

def make_patients(seed, count):
    rng = random.Random(seed)
    out = []
    for i in range(count):
        level = rng.choices(list(MIX), MIX.values())[0]
        systolic = rng.choice([rng.randint(70, 89), rng.randint(150, 200)]) if level == 5 else rng.randint(105, 150)
        out.append(dict(id=f"s{seed}p{i}", level=level, dept=rng.choice(agents.DEPARTMENTS), age=rng.randint(1, 90),
                        hours=rng.randint(*HOURS[level]), hr=rng.randint(*HEART[level]), sys=systolic, dia=rng.randint(62, 95)))
    return out

def admit(p):
    now.update(level=p["level"], dept=p["dept"])
    vitals = {"blood_pressure": {"systolic": p["sys"], "diastolic": p["dia"]}, "heart_rate": p["hr"]}
    return smart_hospital.run_patient_flow(p["id"], vitals, p["id"] + "@example.com", "Other", p["age"],
                                           ["test"], p["hours"])["status"]["ConflictResolver"]

def simulate(patients, per_tick=5):
    """Five arrivals a minute until everyone has arrived, then run until the queue is empty."""
    reset()
    todo, waiting, waits, wrong, tick = list(patients), {}, [], 0, 0
    while todo or waiting:
        sql("UPDATE doctors SET busy_till = busy_till - INTERVAL '1 minute' WHERE is_busy")
        agents.get_doctor_status()
        still = {row[0] for row in sql("SELECT patient_name FROM queue JOIN patient_info USING (patient_id)")}
        left = [waiting[i][0] for i in waiting if i in still]
        for i in [i for i in waiting if i not in still]:
            p, since = waiting.pop(i)
            waits.append((p["level"], tick - since))
            wrong += any(q["dept"] == p["dept"] and q["level"] > p["level"] for q in left)
        for p in todo[:per_tick]:
            status = admit(p)
            if status == "Queued": waiting[p["id"]] = (p, tick)
            elif status == "Success": waits.append((p["level"], 0))
            else: raise SystemExit(f"Unexpected result: {status}")
        todo, tick = todo[per_tick:], tick + 1
        if tick > 5000: raise SystemExit("The queue never emptied.")
    return waits, wrong

SEEDS, COUNT = range(1, 6), 200
print(f"{len(SEEDS)} simulated rushes of {COUNT} patients, waits in simulated minutes\n")
print(f"{'':<26}{'Level 5':>9}{'Level 4-5':>11}{'Level 1-2':>11}{'Everyone':>10}{'Longest':>9}{'Longest L5':>12}{'Wrong order':>13}")
for name, score in POLICIES.items():
    agents.Patient.calculate_priority = score
    waits, wrong = [], 0
    for seed in SEEDS:
        w, x = simulate(make_patients(seed, COUNT)); waits += w; wrong += x
    avg = lambda levels: mean(t for l, t in waits if l in levels)
    print(f"{name:<26}{avg({5}):>9.1f}{avg({4, 5}):>11.1f}{avg({1, 2}):>11.1f}{avg({1, 2, 3, 4, 5}):>10.1f}"
          f"{max(t for _, t in waits):>9}{max(t for l, t in waits if l == 5):>12}{wrong:>13}")
print("Wrong order = a patient taken from the queue while a more severe one in the same department kept waiting.\n")

reset()
people, recovered = make_patients(99, 50), 0
now["down"] = True
failed = sum(admit(p) == "Failed" for p in people)
now["down"] = False
for p in people:
    try: recovered += admit(p) in ("Success", "Queued")
    except agents.DuplicatePatientError: pass
print(f"AI outage: {failed} admissions failed, {recovered} of {len(people)} patients could retry afterwards")
