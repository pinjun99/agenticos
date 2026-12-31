"""A member may decide a write that used their own personal MCP connection.

The call still waits, so the person sees the tool and its arguments. They need
no organization-wide `approvals:decide`. Another member still cannot decide it,
and a shared organization connection keeps the existing queue rule.
"""

import uuid
from datetime import UTC, datetime

import pytest
from pydantic_ai import ApprovalRequired, RunContext
from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.test import TestModel
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.usage import RunUsage
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agents import mcp
from app.agents.approval import ApprovalMode
from app.agents.capabilities.approval import ApprovalGate
from app.agents.factory import build_agent
from app.agents.model_resolver import ModelRequestSpec, ResolvedCredential
from app.agents.spec import AgentSpec, PersonalMcpServerRef
from app.api.routes.v1.runs import get_parked_calls
from app.core.exceptions import AuthorizationError
from app.core.permissions import AuthContext, OrgRoleName, Perm
from app.core.secret_kinds import ApiKeySecret
from app.db.models.agent import Agent
from app.db.models.agent_run import AgentRun, ApprovalStatus, RunStatus, RunSurface, ToolApproval
from app.db.models.conversation import Conversation
from app.db.models.mcp_connection import McpConnection
from app.db.models.organization import Organization, OrganizationMember
from app.db.models.user import User
from app.repositories.agent_run import ApprovalFilters
from app.schemas.conversation import HistoryProvenance
from app.services.agent_runner import (
    AgentRunnerService,
    ApprovalChannel,
    PausedRunState,
    PreparedRun,
)
from app.services.approval_policy import may_resume_parked
from app.services.approvals import ApprovalService, past_own_call
from app.services.authz import PrincipalService
from app.services.mcp_connection import build_toolsets_for_agent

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
        engine: AsyncEngine,
        monkeypatch: pytest.MonkeyPatch,
        tool_mode: ApprovalMode,
    ) -> None:
        org = await _org(db)
        member = await _member(db, org, OrgRoleName.MEMBER)
        operator = await _member(db, org, OrgRoleName.OPERATOR)
        ref = PersonalMcpServerRef(
            account="personal",
            catalog_key="atlassian",
            tool_approval={"confluence_create_page": tool_mode},
        )
        spec = AgentSpec(name="Shared agent", mcp_servers=[ref])
        agent = Agent(
            organization_id=org.id,
            slug="shared",
            name=spec.name,
            draft_spec=spec.model_dump(mode="json"),
        )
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
        run = AgentRun(
            organization_id=org.id,
            agent_id=agent.id,
            user_id=member.user_id,
            conversation_id=chat.id,
            surface=RunSurface.WEB.value,
            status=RunStatus.RUNNING.value,
            started_at=_NOW,
        )
        db.add(run)
        await db.flush()
        run_id = run.id

        def confluence_create_page(title: str, space: str) -> str:
            pytest.fail("The MCP write ran before its approval")

        class StubMcpToolset(FunctionToolset[object]):
            include_instructions = False

            def __init__(self, *_args: object, **_kwargs: object) -> None:
                super().__init__([confluence_create_page])

        async def probe(_url: str, _headers: dict[str, str]) -> None:
            pass

        monkeypatch.setattr(mcp, "probe_mcp_server", probe)
        monkeypatch.setattr(mcp, "MCPToolset", StubMcpToolset)
        resolved = await build_toolsets_for_agent(
            db, organization_id=org.id, refs=spec.mcp_servers, sender_user_id=member.user_id
        )
        channel = ApprovalChannel(organization_id=org.id, agent_id=agent.id, run_id=run_id)
        built = build_agent(
            spec,
            ModelRequestSpec(
                profile_id=uuid.uuid4(),
                label="GPT-4.1",
                provider="openai",
                model="gpt-4.1",
                params={},
                credential=ResolvedCredential(
                    provider="openai", secret=ApiKeySecret(api_key="sk-test-key")
                ),
                fallbacks=[],
            ),
            organization_id=org.id,
            agent_id=agent.id,
            run_id=run_id,
            request_approval=channel,
            extra_toolsets=resolved.toolsets,
        )

        [toolset] = resolved.toolsets
        tool_name = f"atlassian_{_WRITE}"
        call = ToolCallPart(tool_name, _ARGS, tool_call_id=_CALL_ID)
        ctx = RunContext(deps=built.deps, model=TestModel(), usage=RunUsage())
        async with toolset:
            tool = (await toolset.get_tools(ctx))[tool_name]

            async def execute(args: dict[str, str]) -> str:
                return await toolset.call_tool(tool_name, args, ctx, tool)

            with pytest.raises(ApprovalRequired):
                await ApprovalGate().wrap_tool_execute(
                    ctx, call=call, tool_def=tool.tool_def, args=_ARGS, handler=execute
                )
        await AgentRunnerService(db).finish(
            PreparedRun(run=run, agent=agent, spec=spec, built=built, approvals=channel),
            status=RunStatus.AWAITING_APPROVAL,
            paused_state=PausedRunState(
                messages=ModelMessagesTypeAdapter.dump_python(
                    [
                        ModelRequest(parts=[UserPromptPart("Create a Confluence page")]),
                        ModelResponse(parts=[call]),
                    ],
                    mode="json",
                ),
                tool_call_ids=channel.parked,
            ),
        )
        await db.commit()

        async with AsyncSession(engine) as reopened:
            [parked] = await get_parked_calls(run_id, AgentRunnerService(reopened), member)
            assert parked.tool_call_id == _CALL_ID
            assert parked.tool_args == _ARGS
            may_self_approve = tool_mode == "default"
            assert parked.personal_mcp is may_self_approve
            assert parked.may_decide is may_self_approve
            assert parked.may_approve is may_self_approve
            approvals = ApprovalService(reopened)
            decider = member
            if not may_self_approve:
                for approved in (True, False):
                    with pytest.raises(AuthorizationError):
                        await approvals.decide(member, parked.id, approved=approved)
                decider = operator
            decided = await approvals.decide(decider, parked.id, approved=True)
            assert decided.status == ApprovalStatus.APPROVED.value
            assert decided.decided_by_user_id == decider.user_id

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
