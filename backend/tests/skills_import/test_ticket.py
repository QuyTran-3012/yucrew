import json

from aegisflow.skills_import.ticket import parse_ticket


def test_ticket_uses_scan_and_filters_unknown_names():
    candidate = {
        "id": "one",
        "kind": "skill",
        "findings": [{"code": "script", "severity": "danger", "file": "SKILL.md", "line": 1}],
        "parts": [],
    }
    answer = {
        "candidateId": "one",
        "kind": "skill",
        "verdict": "use",
        "reason": "ok",
        "stages": ["known", "system", "unknown"],
        "outsideStages": None,
        "when": [],
        "overlaps": [{"skill": "missing", "relation": "same", "note": "x"}],
        "findings": [],
        "dangerous": False,
        "parts": [],
    }
    ticket = parse_ticket(json.dumps(answer), candidate, {"known"}, {"existing"})
    assert ticket.stages == ("known",)
    assert ticket.overlaps == ()
    assert ticket.dangerous is True
    assert ticket.findings[0].code == "script"
