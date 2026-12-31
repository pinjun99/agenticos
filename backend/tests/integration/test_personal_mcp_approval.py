"""A member may decide a write that used their own personal MCP connection.

The call still waits, so the person sees the tool and its arguments. They need
no organization-wide `approvals:decide`. Another member still cannot decide it,
and a shared organization connection keeps the existing queue rule.
"""

import uuid
from datetime import UTC, datetime

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import mcp
from app.agents.approval import ApprovalMode
from app.agents.model_resolver import ModelRequestSpec
from app.agents.spec import AgentSpec, PersonalMcpServerRef
from app.api.routes.v1.runs import get_parked_calls
from app.core.exceptions import AuthorizationError
from app.core.permissions import AuthContext, OrgRoleName
from app.db.models.agent import Agent
from app.db.models.agent_run import AgentRun, ApprovalStatus, RunStatus, RunSurface, ToolApproval
from app.db.models.background_job import BackgroundJob
from app.db.models.conversation import Conversation
from app.db.models.mcp_connection import McpConnection
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.user import User
from app.db.session import get_db_context
from app.repositories import conversation_repo
from app.repositories.agent_run import ApprovalFilters
from app.schemas.conversation import HistoryProvenance
from app.services.agent_runner import AgentRunnerService, PausedRunState
from app.services.approvals import ApprovalService
from app.services.parked_runs import ParkedRunService
from app.worker.jobs import CONTINUE_WEB_CHAT, ContinueWebChat
from app.worker.tasks.run_tasks import continue_web_chat
from tests.integration.test_platform_flows import _keyed_model_profile, _published_agent, _tenant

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

    @pytest.mark.parametrize("tool_mode", ["default", "required"])
    async def test_reopened_chat_uses_the_personal_binding_approval_policy(
        self,
        db: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
        tool_mode: ApprovalMode,
    ) -> None:
        tenant = await _tenant(db, name="MCP-approvals")
        org = tenant.organization
        member = await _member(db, org, OrgRoleName.MEMBER)
        operator = await _member(db, org, OrgRoleName.OPERATOR)
        ref = PersonalMcpServerRef(
            account="personal",
            catalog_key="atlassian",
            tool_approval={_WRITE: tool_mode},
        )
        model = await _keyed_model_profile(db, tenant)
        agent = await _published_agent(
            db,
            tenant,
            spec=AgentSpec(name="Shared agent", model_profile_id=model.id, mcp_servers=[ref]),
        )
        agent.visibility = "org"
        chat = Conversation(organization_id=org.id, user_id=member.user_id)
        db.add_all(
            [
                agent,
                chat,
                McpConnection(
                    scope="user",
                    user_id=member.user_id,
                    name="my-atlassian",
                    catalog_key=ref.catalog_key,
                    url="https://confluence.example.com/mcp",
                ),
            ]
        )
        await db.flush()
        writes: list[dict[str, str]] = []

        def confluence_create_page(title: str, space: str) -> str:
            writes.append({"title": title, "space": space})
            return "Created the Confluence page."

        class StubMcpToolset(FunctionToolset[object]):
            include_instructions = False

            def __init__(self, *_args: object, **_kwargs: object) -> None:
                super().__init__([confluence_create_page])

        async def probe(_url: str, _headers: dict[str, str]) -> None:
            pass

        async def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
            for message in messages:
                for part in message.parts:
                    if isinstance(part, ToolReturnPart) and part.tool_call_id == _CALL_ID:
                        return ModelResponse(parts=[TextPart(str(part.content))])
            return ModelResponse(
                parts=[ToolCallPart(f"atlassian_{_WRITE}", _ARGS, tool_call_id=_CALL_ID)]
            )

        monkeypatch.setattr(mcp, "probe_mcp_server", probe)
        monkeypatch.setattr(mcp, "MCPToolset", StubMcpToolset)
        monkeypatch.setattr(ModelRequestSpec, "build", lambda self: FunctionModel(respond))

        _, run = await AgentRunnerService(db).execute(
            member,
            agent.id,
            "Create a Confluence page",
            surface=RunSurface.WEB,
            conversation_id=chat.id,
            acts_for_sender=True,
        )
        assert run.status == RunStatus.AWAITING_APPROVAL.value
        assert writes == []
        await db.commit()

        async with get_db_context() as reopened:
            runner = AgentRunnerService(reopened)
            [parked] = await get_parked_calls(run.id, runner, member)
            assert parked.tool_call_id == _CALL_ID
            assert parked.tool_args == _ARGS
            may_self_approve = tool_mode == "default"
            assert parked.personal_mcp is may_self_approve
            assert parked.may_decide is may_self_approve
            assert parked.may_approve is may_self_approve
            approvals = ParkedRunService(
                reopened, runner=runner, approvals=ApprovalService(reopened)
            )
            decider = member
            if not may_self_approve:
                for approved in (True, False):
                    with pytest.raises(AuthorizationError):
                        await approvals.decide(member, parked.id, approved=approved, note=None)
                decider = operator
            decided = await approvals.decide(decider, parked.id, approved=True, note=None)
            assert decided.approval.status == ApprovalStatus.APPROVED.value
            assert decided.approval.decided_by_user_id == decider.user_id
            assert decided.continues_in_chat is True
            await reopened.commit()

        job = (
            await db.scalars(
                select(BackgroundJob).where(BackgroundJob.kind == CONTINUE_WEB_CHAT.kind)
            )
        ).one()
        await continue_web_chat(ContinueWebChat.model_validate(job.payload))

        await db.refresh(run)
        assert run.status == RunStatus.COMPLETED.value
        assert writes == [_ARGS]
        messages = await conversation_repo.get_messages_by_run(db, run.id)
        assert any(
            message.conversation_id == chat.id
            and message.role == "assistant"
            and message.content == "Created the Confluence page."
            for message in messages
        )
