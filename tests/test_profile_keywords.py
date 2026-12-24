"""The search profile's keywords: revisions reach a saved profile once (robotics, 24 Dec 2026)."""
from jobfinder.config import PROFILE_DEFAULT, upgrade_profile

ROBOTICS = ["robotique", "ingenieur robotique", "robotics engineer", "roboticien", "robotique mobile", "ros2"]


def test_robotics_keywords_reach_a_profile_saved_at_revision_3_once():
    saved = {"keywords": ["data scientist", "robotics", "consultant ia"], "keywords_rev": 3, "offer_types": ["job"]}
    up, changed = upgrade_profile(saved)
    assert changed and up["keywords"][:3] == saved["keywords"] and up["keywords"][3:] == ROBOTICS
    assert upgrade_profile(up) == (up, False)
    trimmed = {**up, "keywords": [k for k in up["keywords"] if k != "ros2"]}
    assert upgrade_profile(trimmed) == (trimmed, False)  # deleted by the user: not added back
    assert set(ROBOTICS) <= set(PROFILE_DEFAULT["keywords"])
    assert len(PROFILE_DEFAULT["keywords"]) == len(set(PROFILE_DEFAULT["keywords"]))
