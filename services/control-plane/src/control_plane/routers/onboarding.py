"""Onboarding (Phase 7): an active user with ``onboarded_at`` NULL is sent to the wizard.

Every step is optional, so completing only records the time; whatever was skipped can be done
later from the Connections page. Calling it again keeps the first time.
"""

from datetime import UTC, datetime

from fastapi import APIRouter

from control_plane.audit import record_audit
from control_plane.deps import ActiveUser, SessionDep
from control_plane.schemas.me import OnboardingOut

router = APIRouter(prefix="/me/onboarding", tags=["me"])


@router.post("/complete", response_model=OnboardingOut)
async def complete_onboarding(user: ActiveUser, session: SessionDep) -> OnboardingOut:
    if user.onboarded_at is None:
        user.onboarded_at = datetime.now(UTC)
        await record_audit(
            session,
            actor_id=user.id,
            action="user.onboarded",
            target_type="user",
            target_id=user.id,
        )
        await session.commit()
    return OnboardingOut(onboarded_at=user.onboarded_at)
