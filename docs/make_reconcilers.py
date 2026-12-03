"""Generate pipelines/cloudrun/reconcilers.groovy from the bank's cloudRunDeployPipeline.groovy.

Each '// --- ... ---' block (except '// --- Deploy Service ---') becomes one method. The block
text is copied byte for byte; only the indentation moves (28 -> 4 spaces).
"""
import re, sys
from pathlib import Path

src = Path(sys.argv[1]).read_text().splitlines()
out = Path(sys.argv[2])
NAMES = {
    "Reconcile Vertex AI Reasoning Engine (agentengine.yaml)": "reconcileAgentEngine",
    "Reconcile Vertex AI RAG Engine Corpora (ragengine.yaml)": "reconcileRagEngine",
    "Deploy Service": None,  # replaced by the Control Tower gated deploy
    "Deploy Trigger": "deployTrigger",
    "Deploy Job": "deployJob",
    "Deploy Pub/Sub (listener.yaml)": "deployListener",
    "Deploy Worker Pool": "deployWorkerPool",
    "Deploy CREMA & Parameter Manager": "deployCrema",
    "Deploy Cloud Scheduler Poke (scheduler.yaml)": "deploySchedulerPoke",
}
marker = re.compile(r"^ {28}// --- (.+) ---$")
starts = [(i, marker.match(l).group(1)) for i, l in enumerate(src) if marker.match(l)]
assert [t for _, t in starts] == list(NAMES), [t for _, t in starts]
loop_end = next(i for i in range(starts[-1][0], len(src)) if src[i] == " " * 24 + "}")
bounds = [s for s, _ in starts] + [loop_end]

methods = []
for (start, title), end in zip(starts, bounds[1:]):
    name = NAMES[title]
    lines = src[start:end]
    while lines and not lines[-1].strip():
        lines.pop()
    if name is None:
        continue
    body = []
    for line in lines:
        if line.strip():
            assert line.startswith(" " * 28), line
            body.append("    " + line[28:])
        else:
            body.append("")
    sig = (f"def {name}(String appDir, String appName, String[] changedFiles, "
           f"String PROJECT_ID, String REGION) {{")
    methods.append("\n".join([sig, *body, "}"]))

header = """// The bank's reconcile steps for one app folder of the config repository, moved here from
// the bank's cloudRunDeployPipeline.groovy WITHOUT CHANGES (generated, do not edit by hand:
// docs/make_reconcilers.py). Only "Deploy Service" is not here: the Control Tower gated deploy
// (athena check-deploy / athena deploy) replaces it.
//
// Each method keeps the bank's names: appDir, appName, changedFiles (String[], as the bank's
// split() gives it), PROJECT_ID and REGION.
//
// NOT gated by Control Tower: Eventarc triggers, jobs, Pub/Sub, worker pools, CREMA, scheduler.
"""
out.write_text(header + "\n" + "\n\n".join(methods) + "\n\nreturn this\n")
print(f"{out}: {len(methods)} methods, {sum(m.count(chr(10)) + 1 for m in methods)} lines")
