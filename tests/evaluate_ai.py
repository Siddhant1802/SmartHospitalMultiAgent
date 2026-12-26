"""Scores the AI triage agent on 40 made-up patients with expected answers.

Run from the project folder (needs GROQ_API_KEY in .env; does not touch the database):

    python tests/evaluate_ai.py              # current prompt
    python tests/evaluate_ai.py --baseline   # old prompt, without the severity scale

The expected answers were written for this demo and are not clinically validated.
"""
import csv, os, sys, time
from pathlib import Path

root = Path(__file__).resolve().parent.parent
from dotenv import load_dotenv
load_dotenv(root / ".env")
if not os.getenv("GROQ_API_KEY"):
    sys.exit("GROQ_API_KEY not found. Add it to a .env file in the project folder.")
os.environ.setdefault("DATABASE_URL", "postgresql://unused")  # required by agents.py, never opened here
sys.path.insert(0, str(root / "shmas"))
import agents

C, P, N, D = "Cardiology", "Pediatrics", "Neurology", "Dentist"
# symptoms, age, systolic, diastolic, heart rate, hours, expected level (5 = most severe), expected department
CASES = [
    ("crushing chest pain, sweating, pain spreading to left arm", 62, 85, 50, 128, 1, 5, C),
    ("collapsed, unresponsive, very weak pulse", 70, 65, 40, 30, 0, 5, C),
    ("severe chest pain, fainting, blue lips", 58, 78, 45, 145, 1, 5, C),
    ("chest pressure at rest, shortness of breath", 60, 165, 98, 108, 3, 4, C),
    ("racing irregular heartbeat, dizziness", 66, 105, 65, 150, 4, 4, C),
    ("palpitations on and off, mild breathlessness on stairs", 55, 145, 90, 102, 24, 3, C),
    ("swollen ankles getting worse, tired when walking", 72, 150, 92, 92, 120, 3, C),
    ("occasional skipped heartbeats, otherwise well", 40, 124, 80, 76, 72, 2, C),
    ("slightly high home blood pressure readings, no symptoms", 50, 142, 88, 74, 240, 2, C),
    ("routine heart check-up, no symptoms", 45, 120, 78, 70, 0, 1, C),
    ("sudden face drooping, cannot move right arm, slurred speech", 68, 190, 110, 96, 1, 5, N),
    ("continuous seizure that will not stop", 35, 160, 95, 140, 1, 5, N),
    ("worst headache of life, sudden onset, losing consciousness", 52, 205, 118, 55, 1, 5, N),
    ("first ever seizure, now awake but confused", 29, 138, 85, 108, 2, 4, N),
    ("severe headache, stiff neck, fever, light hurts eyes", 24, 112, 70, 118, 12, 4, N),
    ("migraine with vomiting, not improving with tablets", 33, 130, 84, 90, 18, 3, N),
    ("new numbness in both feet, spreading over days", 47, 128, 80, 82, 96, 3, N),
    ("mild tension headache, comes and goes", 30, 118, 76, 72, 48, 2, N),
    ("tingling in fingers after typing", 38, 120, 78, 70, 168, 2, N),
    ("routine follow-up for well controlled migraine", 41, 118, 75, 68, 0, 1, N),
    ("struggling to breathe, blue lips, very drowsy", 3, 70, 40, 185, 1, 5, P),
    ("limp, unresponsive, high fever, purple rash", 2, 65, 40, 190, 3, 5, P),
    ("severe allergic reaction, throat swelling, wheezing", 7, 75, 42, 160, 1, 5, P),
    ("wheezing, fast breathing, can only speak a few words", 8, 100, 65, 138, 4, 4, P),
    ("vomiting all day, no urine for 12 hours, very sleepy", 4, 82, 50, 150, 24, 4, P),
    ("fever 39.5 C, ear pain, crying", 5, 95, 60, 122, 24, 3, P),
    ("barking cough at night, mild noisy breathing", 3, 95, 60, 118, 12, 3, P),
    ("mild cough and runny nose, playing normally", 6, 98, 62, 92, 48, 2, P),
    ("mild itchy rash on arms, otherwise well", 9, 102, 65, 84, 48, 2, P),
    ("routine childhood check-up, no symptoms", 10, 104, 66, 80, 0, 1, P),
    ("jaw swelling spreading to neck, cannot swallow, trouble breathing", 44, 95, 58, 130, 24, 5, D),
    ("heavy bleeding after tooth removal that will not stop, faint", 57, 88, 52, 126, 5, 5, D),
    ("adult tooth knocked out, bleeding mouth", 26, 128, 82, 98, 1, 4, D),
    ("facial swelling from tooth infection, fever", 39, 132, 84, 106, 48, 4, D),
    ("severe throbbing toothache, cannot sleep", 34, 134, 86, 88, 24, 3, D),
    ("broken tooth with sharp pain when biting", 48, 126, 80, 80, 12, 3, D),
    ("lost filling, slightly sensitive to cold", 42, 120, 78, 72, 48, 2, D),
    ("gums bleed a little when brushing", 31, 118, 76, 70, 240, 2, D),
    ("routine teeth cleaning, no pain", 28, 118, 76, 68, 0, 1, D),
    ("wants information about teeth whitening", 25, 116, 74, 66, 0, 1, D),
]

def main():
    baseline = "--baseline" in sys.argv
    if baseline:
        agents.TRIAGE_SCALE = ""
    delay = float(os.getenv("EVAL_DELAY", "5"))  # seconds between patients, for Groq's free rate limits
    agent = agents.EmergencyTriageAgent()
    rows = []
    for i, (symptoms, age, sys_bp, dia_bp, hr, hours, level, dept) in enumerate(CASES, 1):
        vitals = {"blood_pressure": {"systolic": sys_bp, "diastolic": dia_bp}, "heart_rate": hr}
        patient = agents.Patient("Test", vitals, "test@example.com", "Other", age, symptoms.split(", "), hours)
        state = {"patient": patient, "logs": [], "status": {}, "cache": {}}
        start = time.perf_counter()
        agent(state)
        seconds = time.perf_counter() - start
        ok = state["status"]["EmergencyTriage"] == "Success"
        rows.append(dict(symptoms=symptoms, age=age, expected_level=level, ai_level=patient.triage_level,
                         expected_department=dept, ai_department=patient.department,
                         seconds=round(seconds, 2), error="" if ok else state["logs"][-1]))
        print(f"{i:2}/{len(CASES)}  level {patient.triage_level} (expected {level})  "
              f"{patient.department} (expected {dept})" + ("" if ok else "  FAILED: " + state["logs"][-1][:150]))
        if i < len(CASES):
            time.sleep(delay)

    total = len(rows)
    valid = [r for r in rows if not r["error"]]
    def show(name, hits, out_of):
        print(f"{name:<42}{hits}/{out_of} ({hits / out_of:.0%})")
    critical = [r for r in rows if r["expected_level"] == 5]
    print(f"\nRESULTS: {'OLD prompt (baseline)' if baseline else 'CURRENT prompt'}, model {agents.GROQ_MODEL}")
    show("Usable answers", len(valid), total)
    show("Correct department", sum(r["ai_department"] == r["expected_department"] for r in rows), total)
    show("Exact severity level", sum(r["ai_level"] == r["expected_level"] for r in rows), total)
    show("Severity within 1 level", sum(abs(r["ai_level"] - r["expected_level"]) <= 1 for r in valid), total)
    show("Life-threatening cases rated 5 (ICU)", sum(r["ai_level"] == 5 for r in critical), len(critical))
    if valid:
        times = sorted(r["seconds"] for r in valid)
        print(f"{'Typical response time':<42}{times[len(times) // 2]:.1f} s")
    if len(valid) < total:
        print("Some answers failed. If the errors mention a rate limit, run again with EVAL_DELAY=15.")
    out = root / "tests" / f"ai_results_{'baseline' if baseline else 'current'}.csv"
    with open(out, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys()); writer.writeheader(); writer.writerows(rows)
    print(f"Every answer saved to {out.relative_to(root)}")

if __name__ == "__main__":
    main()
