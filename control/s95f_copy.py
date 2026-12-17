"""Optional TV speaker reinforcement is not included in this repository.

The original project explored using a Samsung S95F TV's speakers as an optional
side/rear reinforcement channel alongside the JBL bar. That integration relies
on separate TV-specific tooling and pairing and is intentionally omitted here.
See docs/LISTENING-IMPRESSIONS.md for a brief high-level note.
"""


def status(state):
    return {
        "enabled": None,
        "ready": False,
        "active": False,
        "label": "TV integration not included",
        "detail": "Optional TV speaker reinforcement is not part of this repository.",
    }


def set_choice(state, enabled, expected):
    raise ValueError("Optional TV speaker integration is not included in this repository.")
