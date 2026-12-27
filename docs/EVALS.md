# Evals: failures, lessons and further limitations

The golden set is in [evals/golden/golden.yaml](../evals/golden/golden.yaml). How to run it is in the [README](../README.md#run-it-locally).

## Results

**The evals do not pass with the local models used here.** What still goes wrong:

- A wrong statement about customer liability reached the user: the code check flagged it and the judge model approved it. This is the most serious open problem.
- Delivered answers often leave out the source file name. Citations depend on the model following the prompt.
- Some correct answers are withheld.
- Ticket questions can miss the point, for example a duplicate-charge summary without the amount.
- The eval judge itself misreads some answers, so results need reading by hand and change between runs.

What I learned:

- Similarity scores cannot check facts. Exact values need an exact check.
- A judge model is another model that can be wrong. It needs its own tests.
- A prompt instruction is not a control. Approval requests stopped appearing on investigations only when code removed the tools.
- Date arithmetic belongs in code. The tool now returns the reporting deadline.
- One eval run is not a reliable measurement.

A larger model may do better. I have not tested that.

## Further limitations

The four most important are in the [README](../README.md#known-limitations).

- **The 30-day near miss.** An early version passed a wrong "30 days" reporting deadline, because it looked similar enough to the policy text. Tier 1b catches the direct wordings now, not all of them.
- The liability wording check catches one phrasing only.
- The injection phrase list and topic list are easy to get around.
- The audit log has no database-level write protection. The cost view is open to both roles.
- One question per request: no follow-up memory.
- The command-line client (`api/agent/cli.py`) skips the guardrails. It is for development only.
- Cost figures are estimates from a price table that I have not verified.
