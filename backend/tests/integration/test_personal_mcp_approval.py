"""A member may decide a write that used their own personal MCP connection.

The call still waits, so the person sees the tool and its arguments. They need
no organization-wide `approvals:decide`. Another member still cannot decide it,
and a shared organization connection keeps the existing queue rule.
"""

import uuid
from datetime import UTC, datetime

import pytest
from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    UserPromptPart,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthorizationError
from app.core.permissions import AuthContext, OrgRoleName, Perm
from app.db.models.agent import Agent
from app.db.models.agent_run import AgentRun, ApprovalStatus, RunStatus, RunSurface, ToolApproval
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.user import User
from app.repositories.agent_run import ApprovalFilters
from app.schemas.conversation import HistoryProvenance
from app.services.agent_runner import AgentRunnerService, PausedRunState
from app.services.approval_policy import may_resume_parked
from app.services.approvals import ApprovalService, past_own_call
from app.services.authz import PrincipalService

pytestmark = [pytest.mark.anyio, pytest.mark.security]

_NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
_WRITE = "confluence_create_page"
_CALL_ID = "call-create-page"
_ARGS = {"title": "Runbook", "space": "ENG"}


async def _member(db: AsyncSession, org: Organization, role: OrgRoleName) -> AuthContext:
    user = User(
        id=uuid.uuid4(),
        email=f"{uuid.uuid4().hex}@example.com",
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    await db.flush()
    db.add(
        OrganizationMember(
            id=uuid.uuid4(), organization_id=org.id, user_id=user.id, role=role.value
        )
    )
    await db.flush()
    return AuthContext(user_id=user.id, organization_id=org.id, role=role.value)


async def _org(db: AsyncSession) -> Organization:
    founder = User(
        id=uuid.uuid4(),
        email=f"{uuid.uuid4().hex}@example.com",
        hashed_password="x",
        is_active=True,
    )
    db.add(founder)
    await db.flush()
    org = Organization(
        id=uuid.uuid4(),
        name="Acme",
        slug=f"acme-{uuid.uuid4().hex[:8]}",
        created_by_user_id=founder.id,
    )
    db.add(org)
    await db.flush()
    return org


async def _parked(
    db: AsyncSession,
    org: Organization,
    owner: AuthContext,
    *,
    personal_mcp: bool,
) -> tuple[AgentRun, ToolApproval]:
    """`owner`'s web chat run, parked on one MCP write."""
    agent = Agent(
        id=uuid.uuid4(),
        organization_id=org.id,
        slug=f"shared-{uuid.uuid4().hex[:8]}",
        name="Shared agent",
        draft_spec={},
    )
    db.add(agent)
    await db.flush()
    approval_id = uuid.uuid4()
    state = PausedRunState(
        messages=ModelMessagesTypeAdapter.dump_python(
            [
                ModelRequest(parts=[UserPromptPart("Create a Confluence page")]),
                ModelResponse(parts=[ToolCallPart(_WRITE, _ARGS, tool_call_id=_CALL_ID)]),
            ],
            mode="json",
        ),
        tool_call_ids={str(approval_id): _CALL_ID},
        history_provenance=HistoryProvenance(
            agent_id=agent.id,
            configuration_digest="a" * 64,
            mcp_destination_digest="b" * 64,
        ),
    )
    run = AgentRun(
        id=uuid.uuid4(),
        organization_id=org.id,
        agent_id=agent.id,
        user_id=owner.user_id,
        status=RunStatus.AWAITING_APPROVAL.value,
        surface=RunSurface.WEB.value,
        started_at=_NOW,
        paused_state=state.model_dump(mode="json"),
    )
    db.add(run)
    await db.flush()
    approval = ToolApproval(
        id=approval_id,
        organization_id=org.id,
        run_id=run.id,
        agent_id=agent.id,
        tool_id=_WRITE,
        tool_args=_ARGS,
        status=ApprovalStatus.PENDING.value,
        platform_call=False,
        personal_mcp=personal_mcp,
        created_at=_NOW,
    )
    db.add(approval)
    await db.flush()
    return run, approval


class TestAMemberDecidesTheirOwnPersonalMcpWrite:
    async def test_the_runs_own_member_approves_it(self, db: AsyncSession) -> None:
        org = await _org(db)
        member = await _member(db, org, OrgRoleName.MEMBER)
        _run, approval = await _parked(db, org, member, personal_mcp=True)

        decided = await ApprovalService(db).decide(member, approval.id, approved=True)

        assert decided.status == ApprovalStatus.APPROVED.value
        assert decided.decided_by_user_id == member.user_id
        assert decided.tool_args == _ARGS

    async def test_the_runs_own_member_rejects_it(self, db: AsyncSession) -> None:
        org = await _org(db)
        member = await _member(db, org, OrgRoleName.MEMBER)
        _run, approval = await _parked(db, org, member, personal_mcp=True)

        decided = await ApprovalService(db).decide(member, approval.id, approved=False)

        assert decided.status == ApprovalStatus.REJECTED.value
        assert decided.decided_by_user_id == member.user_id

    async def test_another_member_cannot_decide_it(self, db: AsyncSession) -> None:
        org = await _org(db)
        owner = await _member(db, org, OrgRoleName.MEMBER)
        other = await _member(db, org, OrgRoleName.MEMBER)
        _run, approval = await _parked(db, org, owner, personal_mcp=True)

        with pytest.raises(AuthorizationError):
            await ApprovalService(db).decide(other, approval.id, approved=True)

        await db.refresh(approval)
        assert approval.status == ApprovalStatus.PENDING.value

    async def test_an_organization_connection_still_needs_approvals_decide(
        self, db: AsyncSession
    ) -> None:
        org = await _org(db)
        member = await _member(db, org, OrgRoleName.MEMBER)
        _run, approval = await _parked(db, org, member, personal_mcp=False)

        with pytest.raises(AuthorizationError):
            await ApprovalService(db).decide(member, approval.id, approved=True)

        await db.refresh(approval)
        assert approval.status == ApprovalStatus.PENDING.value

    async def test_an_operator_may_still_approve_a_personal_mcp_write(
        self, db: AsyncSession
    ) -> None:
        org = await _org(db)
        member = await _member(db, org, OrgRoleName.MEMBER)
        operator = await _member(db, org, OrgRoleName.OPERATOR)
        _run, approval = await _parked(db, org, member, personal_mcp=True)

        decided = await ApprovalService(db).decide(operator, approval.id, approved=True)

        assert decided.status == ApprovalStatus.APPROVED.value
        assert decided.decided_by_user_id == operator.user_id

    async def test_the_member_lists_only_their_own_personal_mcp_write(
        self, db: AsyncSession
    ) -> None:
        org = await _org(db)
        member = await _member(db, org, OrgRoleName.MEMBER)
        other = await _member(db, org, OrgRoleName.MEMBER)
        _own_run, own = await _parked(db, org, member, personal_mcp=True)
        await _parked(db, org, other, personal_mcp=True)
        await _parked(db, org, member, personal_mcp=False)

        rows, total = await ApprovalService(db).list_approvals(member, filters=ApprovalFilters())

        assert total == 1
        assert [row.id for row in rows] == [own.id]
        assert rows[0].may_approve is True

    async def test_the_parked_card_lets_the_member_decide(self, db: AsyncSession) -> None:
        org = await _org(db)
        member = await _member(db, org, OrgRoleName.MEMBER)
        run, approval = await _parked(db, org, member, personal_mcp=True)

        parked = await AgentRunnerService(db).parked_calls(member, run, for_decision=True)

        assert len(parked) == 1
        assert parked[0].id == approval.id
        assert parked[0].tool_args == _ARGS
        assert parked[0].may_decide is True
        assert parked[0].may_approve is True

    async def test_the_member_may_continue_the_run_after_approving(self, db: AsyncSession) -> None:
        org = await _org(db)
        member = await _member(db, org, OrgRoleName.MEMBER)
        run, approval = await _parked(db, org, member, personal_mcp=True)
        await ApprovalService(db).decide(member, approval.id, approved=True)
        await db.refresh(run)

        assert may_resume_parked(
            holds_approvals_decide=PrincipalService.holds(member, Perm.APPROVALS_DECIDE),
            past_own_call=await past_own_call(db, member, run),
        )
