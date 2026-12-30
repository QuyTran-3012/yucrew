"""Kiểm phiếu AI, giữ kết quả quét làm nguồn duy nhất về nguy hiểm."""

from aegisflow.api.skill_searches import SkillSearchTicket
from aegisflow.skills_import.kinds import _plain


def parse_ticket(text: str, candidate: dict, stages: set[str], skills: set[str]) -> SkillSearchTicket:
    ticket = SkillSearchTicket.model_validate_json(text, strict=True)
    if ticket.candidateId != candidate["id"] or ticket.kind != candidate["kind"]:
        raise ValueError("candidate mismatch")
    findings = candidate["findings"]
    return SkillSearchTicket.model_validate(
        ticket.model_dump()
        | {
            "reason": _plain(ticket.reason),
            "outsideStages": _plain(ticket.outsideStages) if ticket.outsideStages is not None else None,
            "stages": tuple(stage for stage in ticket.stages if stage in stages),
            "overlaps": tuple(
                overlap.model_copy(update={"note": _plain(overlap.note)})
                for overlap in ticket.overlaps
                if overlap.skill in skills
            ),
            "findings": findings,
            "dangerous": any(finding["severity"] == "danger" for finding in findings),
            "parts": candidate["parts"],
        }
    )
