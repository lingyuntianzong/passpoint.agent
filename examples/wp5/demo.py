"""Run with python -m examples.wp5.demo. Uses only synthetic local data."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from astrometric.local_orchestration import Presentation
from astrometric.model import ModelGateway, mock_explanation
from astrometric.phase2_contracts import Attempt, MissedDay, ProfileAccess
from examples.phase2.samples import ECOLOGY, LEARNER, REVIEW, ecology_pack
from examples.wp5.fixtures import SyntheticProgress


def main() -> None:
    with TemporaryDirectory(prefix="passpoint-wp5-") as folder:
        path = Path(folder) / "synthetic.sqlite3"
        progress = SyntheticProgress(path)
        agent = progress.agent(model=ModelGateway(mock_explanation, simulated=True))
        review = agent.show(ECOLOGY.id, REVIEW, presentation=Presentation(friendly=True))
        confirmed = agent.confirm_missed(ECOLOGY.id, MissedDay("confirm-demo", ECOLOGY.start_date, REVIEW))

        # The synthetic issuer saves the record locally. The answer path receives only its ID and a choice.
        issued = Attempt("assessment-demo", ECOLOGY.id, ecology_pack().ref, "diagnostic", REVIEW,
                         "diagnostic", False, None)
        attempt_id = progress.issue(ProfileAccess(LEARNER, ECOLOGY.id), issued)
        offered = agent.question(ECOLOGY.id, attempt_id)
        assessed = agent.submit_answer(ECOLOGY.id, attempt_id, answer="生产者", presentation=Presentation(explain=True))
        reopened = SyntheticProgress(path).agent().show(ECOLOGY.id, REVIEW)
        print(json.dumps({
            "synthetic": True,
            "review_version": review.snapshot.decision.plan.version,
            "confirm_dates": [reminder.day.isoformat() for reminder in review.reminders],
            "confirmed_days": [day.isoformat() for day in confirmed.snapshot.confirmed_missed],
            "offered_item": offered.id,
            "score": assessed.score.points,
            "applied_version": assessed.receipt.applied_plan_version,
            "reopened_version": reopened.snapshot.decision.plan.version,
            "model_status": assessed.model["status"],
            "model_simulated": assessed.model["simulated"],
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
