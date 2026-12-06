"""
Fills docs/report.html with an appendix (the three prompts exactly as sent + the
JSON each one returned, for the VIP payment sample) and prints it to PDF with
headless Chrome.

    python -m scripts.build_report
"""

import html
import json
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DEMO_DELAY", "0")

from backend import db, workflow  # noqa: E402
from backend.engines import get_engine  # noqa: E402
from backend.samples import SAMPLES  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
REPORT = os.path.join(ROOT, "docs", "report.html")
PDF = os.path.join(ROOT, "docs", "ResolveAI_Final_Report.pdf")
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

# ---- 1. run one sample through the chain and capture prompts + outputs ----
db.reset_connection(os.path.join(tempfile.mkdtemp(), "appendix.db"))
engine = get_engine()
sample = next(s for s in SAMPLES if s["key"] == "payment")
c = workflow.create_complaint(sample)
prompts, outputs = {}, {}
for ev in workflow.run_pipeline(c["id"], engine):
    if ev["type"] == "stage_start":
        prompts[ev["stage"]] = ev["prompt"]
    elif ev["type"] == "stage_done":
        outputs[ev["stage"]] = ev["output"]

from backend.prompts import SYSTEM  # noqa: E402

parts = [f"""<h2>Appendix A. The three prompts and generated responses</h2>
<p>Sample: <b>{html.escape(sample['title'])}</b>. Engine used for this appendix: <b>{html.escape(engine.label)}</b>.
The same prompts are sent to any provider chosen in the app. Every prompt is sent with this system prompt:</p>
<pre>{html.escape(SYSTEM)}</pre>"""]
names = {"classify": "Prompt 1 - Classification", "prioritise": "Prompt 2 - Prioritisation", "respond": "Prompt 3 - Response generation"}
for key, title in names.items():
    parts.append(f"""<h3>{title} (as sent)</h3><pre>{html.escape(prompts[key])}</pre>
<h3>Generated response {list(names).index(key) + 1}</h3><pre>{html.escape(json.dumps(outputs[key], indent=2, ensure_ascii=False))}</pre>""")
v = outputs["validate"]
parts.append(f"""<h3>Safety checks on that output</h3><table><tr><th>Check</th><th>Result</th><th>Detail</th></tr>
{''.join(f"<tr><td>{html.escape(x['check'])}</td><td>{x['status']}</td><td>{html.escape(x['detail'])}</td></tr>" for x in v['checks'])}</table>""")
appendix = "\n".join(parts)

src = open(REPORT, encoding="utf-8").read()
src = re.sub(r"<!--APPENDIX-->.*?<!--/APPENDIX-->", lambda _: f"<!--APPENDIX-->\n{appendix}\n<!--/APPENDIX-->", src, flags=re.S)
open(REPORT, "w", encoding="utf-8").write(src)
print("Appendix written with", engine.label)

# ---- 2. print to PDF ----
if not os.path.exists(CHROME):
    sys.exit("Google Chrome not found. Open docs/report.html and use Cmd/Ctrl+P > Save as PDF.")
subprocess.run([
    CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--virtual-time-budget=8000",
    f"--print-to-pdf={PDF}", "file://" + REPORT,
], check=True, capture_output=True, timeout=120)
print("PDF:", PDF, f"({os.path.getsize(PDF) // 1024} KB)")
