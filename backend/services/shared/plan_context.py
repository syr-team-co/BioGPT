"""Non-authoritative, lossless views of a confirmed Plan for model context.

Never mutate the stored Plan, contract, source request or approval hash. This
only avoids expressing exactly the same instructions twice in one prompt.
"""

from copy import deepcopy


def execution_plan_view(plan: dict) -> dict:
    view = deepcopy(plan)
    steps = view.get("specialist_plan")
    if (isinstance(steps, list) and steps and all(isinstance(step, str) for step in steps)
            and view.get("instruction") == "\n".join(steps)):
        view.pop("instruction")
    return view
