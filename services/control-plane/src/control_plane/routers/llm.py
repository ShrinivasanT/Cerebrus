"""Admin LLM gateway routes."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from control_plane.audit import record_audit
from control_plane.deps import AdminUser, SessionDep, require_admin
from control_plane.llm_client import GatewayError, LLMClient, NoChatModelError, get_llm_client
from control_plane.schemas.llm import LlmTestRequest, LlmTestResponse

router = APIRouter(prefix="/admin/llm", tags=["admin: llm"], dependencies=[Depends(require_admin)])


@router.post("/test", response_model=LlmTestResponse)
async def test_llm(
    session: SessionDep,
    admin: AdminUser,
    client: Annotated[LLMClient, Depends(get_llm_client)],
    body: LlmTestRequest | None = None,
) -> LlmTestResponse:
    request = body or LlmTestRequest()
    try:
        # `user` makes the gateway attribute cost to this admin.
        result = await client.chat_test(request.prompt, str(admin.id))
    except NoChatModelError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    except GatewayError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None
    # Audit keys avoid the words the scrubber treats as sensitive (e.g. "token").
    await record_audit(
        session,
        actor_id=admin.id,
        action="llm.test",
        target_type="llm",
        metadata={
            "model": result.model,
            "fallback_used": result.fallback_used,
            "usage": {
                "prompt": result.prompt_tokens,
                "completion": result.completion_tokens,
                "total": result.total_tokens,
            },
        },
    )
    await session.commit()
    return LlmTestResponse(
        model=result.model,
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        total_tokens=result.total_tokens,
        cost_usd=result.cost_usd,
        fallback_used=result.fallback_used,
    )
