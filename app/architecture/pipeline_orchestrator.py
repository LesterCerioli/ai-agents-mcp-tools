
from __future__ import annotations

import asyncio
import inspect
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any

from pydantic import AliasChoices, BaseModel, Field

from app.agents.design_pattern_agent import DesignPatternRecommenderAgent
from app.agents.quality_assessment_agent import ArchitectureQualityAssessmentAgent
from app.agents.solid_agent import SOLIDPrinciplesEnforcerAgent
from app.architecture.agents.architecture_pattern_selector import ArchitecturePatternSelector
from app.architecture.agents.business_objective_parser import BusinessObjectiveParserAgent
from app.architecture.agents.decision_engine import SolutionArchitectureDecisionEngine
from app.architecture.agents.solution_flow_diagram import SolutionFlowDiagramAgent
from app.architecture.agents.system.design_partner_orchestrator import DesignPartnerOrchestrator
from app.architecture.agents.system.hexagonal_design_partner import HexagonalDesignPartnerAgent
from app.architecture.agents.system.microservices_design_partner import (
    MicroservicesDesignPartnerAgent,
)
from app.architecture.agents.system.monolith_architecture_design_partner import (
    MonolithArchitectureDesignPartnerAgent,
)
from app.architecture.agents.system.monolith_design_partner import MonolithDesignPartnerAgent
from app.architecture.agents.validation_agent import SolutionArchitectureValidationAgent
from app.architecture.context.pipeline_context import PipelineContext
from app.architecture.schemas.design_partner_plan import DesignPartnerPlan
from app.architecture.schemas.design_patterns import PatternRecommendationReport
from app.architecture.schemas.feedback import (
    ArchitectureStage,
    PipelineExecutionLog,
    PipelineStatus,
    StageExecutionEntry,
    StageExecutionStatus,
)
from app.architecture.schemas.quality_assessment import QualityAssessmentReport
from app.architecture.schemas.requirements import ArchitectureRequirements
from app.architecture.schemas.solid import SOLIDComplianceReport
from app.architecture.schemas.solution import (
    ArchitecturePattern,
    SolutionArchitectureDecision,
    SolutionFlowDiagram,
    ValidationReport,
)
from app.architecture.schemas.system_design import SystemDesignOutput

if TYPE_CHECKING:
    from app.llm.base import BaseLLMProvider


BUSINESS_OBJECTIVE_PARSER = "business_objective_parser"
SOLUTION_DECISION_ENGINE = "solution_decision_engine"
SOLUTION_FLOW_DIAGRAM = "solution_flow_diagram"
SOLUTION_VALIDATION = "solution_validation"
ARCHITECTURE_PATTERN_SELECTOR = "architecture_pattern_selector"
DESIGN_PARTNER_ORCHESTRATOR = "design_partner_orchestrator"
SOLID_ENFORCER = "solid_enforcer"
DESIGN_PATTERN_RECOMMENDER = "design_pattern_recommender"
QUALITY_ASSESSMENT = "quality_assessment"

MICROSERVICES_DESIGN_PARTNER = "microservices_design_partner"
HEXAGONAL_DESIGN_PARTNER = "hexagonal_design_partner"
MONOLITH_DESIGN_PARTNER = "monolith_design_partner"
MONOLITH_ARCHITECTURE_DESIGN_PARTNER = "monolith_architecture_design_partner"

_AGENT_KEY_ALIASES: dict[str, str] = {
    "parser": BUSINESS_OBJECTIVE_PARSER,
    "requirements_parse": BUSINESS_OBJECTIVE_PARSER,
    "decision_engine": SOLUTION_DECISION_ENGINE,
    "decision": SOLUTION_DECISION_ENGINE,
    "solution_strategy": SOLUTION_DECISION_ENGINE,
    "flow_diagram": SOLUTION_FLOW_DIAGRAM,
    "diagram": SOLUTION_FLOW_DIAGRAM,
    "validation": SOLUTION_VALIDATION,
    "selector": ARCHITECTURE_PATTERN_SELECTOR,
    "pattern_selector": ARCHITECTURE_PATTERN_SELECTOR,
    "design_partner": DESIGN_PARTNER_ORCHESTRATOR,
    "solid": SOLID_ENFORCER,
    "solid_analysis": SOLID_ENFORCER,
    "pattern_recommender": DESIGN_PATTERN_RECOMMENDER,
    "design_patterns": DESIGN_PATTERN_RECOMMENDER,
    "pattern_recommendation": DESIGN_PATTERN_RECOMMENDER,
    "quality": QUALITY_ASSESSMENT,
    "quality_assessment": QUALITY_ASSESSMENT,
}

_PATTERN_TO_PARTNER: dict[ArchitecturePattern, str] = {
    ArchitecturePattern.MICROSERVICES: MICROSERVICES_DESIGN_PARTNER,
    ArchitecturePattern.EVENT_DRIVEN: MICROSERVICES_DESIGN_PARTNER,
    ArchitecturePattern.CQRS: MICROSERVICES_DESIGN_PARTNER,
    ArchitecturePattern.HEXAGONAL: HEXAGONAL_DESIGN_PARTNER,
    ArchitecturePattern.MONOLITH: MONOLITH_DESIGN_PARTNER,
    ArchitecturePattern.LAYERED: MONOLITH_DESIGN_PARTNER,
    ArchitecturePattern.SERVERLESS: MONOLITH_DESIGN_PARTNER,
}

_DESIGN_FIELDS = (
    "microservices_design",
    "hexagonal_design",
    "hexagonal_architecture_design",
    "monolith_design",
    "monolith_architecture_design",
)

_MISSING = object()


class PipelineNode(str, Enum):
    """Individual agent nodes in the architecture execution DAG."""

    BUSINESS_OBJECTIVE_PARSER = "business_objective_parser"
    SOLUTION_DECISION_ENGINE = "solution_decision_engine"
    SOLUTION_FLOW_DIAGRAM = "solution_flow_diagram"
    SOLUTION_VALIDATION = "solution_validation"
    ARCHITECTURE_PATTERN_SELECTOR = "architecture_pattern_selector"
    DESIGN_PARTNER = "design_partner"
    SOLID_ENFORCER = "solid_enforcer"
    DESIGN_PATTERN_RECOMMENDER = "design_pattern_recommender"
    QUALITY_ASSESSMENT = "quality_assessment"


@dataclass(frozen=True)
class StageNode:
    """A DAG node describing one agent stage and its data dependencies."""

    node: PipelineNode
    depends_on: frozenset[PipelineNode] = frozenset()


class PipelineDAGError(ValueError):
    """Raised when the configured pipeline DAG is invalid."""


class PipelineDAG:
    """Directed acyclic graph of architecture agent stages."""

    def __init__(self, nodes: Iterable[StageNode]) -> None:
        node_list = list(nodes)
        self._nodes: dict[PipelineNode, StageNode] = {n.node: n for n in node_list}
        if len(self._nodes) != len(node_list):
            raise PipelineDAGError("Duplicate pipeline node definitions detected.")
        self.validate()

    @property
    def nodes(self) -> dict[PipelineNode, StageNode]:
        return dict(self._nodes)

    @property
    def edges(self) -> list[tuple[PipelineNode, PipelineNode]]:
        """Return ``(dependency, dependent)`` edges in deterministic order."""
        return [
            (dependency, node.node)
            for node in self._nodes.values()
            for dependency in self._ordered(node.depends_on)
        ]

    def dependencies_of(self, node: PipelineNode) -> frozenset[PipelineNode]:
        return self._nodes[node].depends_on

    def dependents_of(self, node: PipelineNode) -> set[PipelineNode]:
        return {
            candidate.node
            for candidate in self._nodes.values()
            if node in candidate.depends_on
        }

    def has_cycle(self) -> bool:
        try:
            self.topological_order()
        except PipelineDAGError:
            return True
        return False

    def topological_order(self) -> list[PipelineNode]:
        """Return a deterministic topological ordering of every node."""
        in_degree = {node: len(definition.depends_on) for node, definition in self._nodes.items()}
        ready = [node for node, degree in in_degree.items() if degree == 0]
        order: list[PipelineNode] = []

        while ready:
            ready.sort(key=self._index)
            current = ready.pop(0)
            order.append(current)
            for node, definition in self._nodes.items():
                if current in definition.depends_on:
                    in_degree[node] -= 1
                    if in_degree[node] == 0:
                        ready.append(node)

        if len(order) != len(self._nodes):
            raise PipelineDAGError("Pipeline DAG contains a cycle.")
        return order

    def validate(self) -> None:
        known = set(self._nodes)
        for node, definition in self._nodes.items():
            missing = definition.depends_on - known
            if missing:
                raise PipelineDAGError(
                    f"Node '{node.value}' depends on unknown node(s): "
                    f"{', '.join(sorted(n.value for n in missing))}"
                )
        if self.has_cycle():
            raise PipelineDAGError("Pipeline DAG contains a cycle.")

    @staticmethod
    def _index(node: PipelineNode) -> int:
        return list(PipelineNode).index(node)

    @classmethod
    def _ordered(cls, nodes: Iterable[PipelineNode]) -> list[PipelineNode]:
        return sorted(nodes, key=cls._index)


def build_default_pipeline_dag() -> PipelineDAG:
    """Build the canonical Solution -> System -> Quality agent DAG."""
    p = PipelineNode
    return PipelineDAG(
        [
            StageNode(p.BUSINESS_OBJECTIVE_PARSER),
            StageNode(p.SOLUTION_DECISION_ENGINE, frozenset({p.BUSINESS_OBJECTIVE_PARSER})),
            StageNode(p.SOLUTION_FLOW_DIAGRAM, frozenset({p.SOLUTION_DECISION_ENGINE})),
            StageNode(p.SOLUTION_VALIDATION, frozenset({p.SOLUTION_FLOW_DIAGRAM})),
            StageNode(
                p.ARCHITECTURE_PATTERN_SELECTOR,
                frozenset({p.SOLUTION_VALIDATION}),
            ),
            StageNode(p.DESIGN_PARTNER, frozenset({p.ARCHITECTURE_PATTERN_SELECTOR})),
            StageNode(p.SOLID_ENFORCER, frozenset({p.DESIGN_PARTNER})),
            StageNode(p.DESIGN_PATTERN_RECOMMENDER, frozenset({p.DESIGN_PARTNER})),
            StageNode(
                p.QUALITY_ASSESSMENT,
                frozenset({p.SOLID_ENFORCER, p.DESIGN_PATTERN_RECOMMENDER}),
            ),
        ]
    )


class PipelineConfiguration(BaseModel):
    """Runtime configuration for a single pipeline execution."""

    max_validation_retries: int = Field(default=1, ge=0)
    fail_on_unresolved_validation: bool = False
    fail_fast: bool = False
    selected_partners: list[str] | None = None
    forced_pattern: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ArchitectureJob(BaseModel):
    """Input to :meth:`ArchitecturePipelineOrchestrator.execute`."""

    job_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    objective: str = Field(description="Natural-language business objective to architect.")
    configuration: PipelineConfiguration = Field(
        default_factory=PipelineConfiguration,
        validation_alias=AliasChoices("configuration", "config"),
    )
    session_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def config(self) -> PipelineConfiguration:
        return self.configuration


class PipelineResult(BaseModel):
    """Output of a complete pipeline execution."""

    job_id: str
    status: PipelineStatus
    log: PipelineExecutionLog
    context: Any
    requirements: ArchitectureRequirements | None = None
    decision: SolutionArchitectureDecision | None = None
    diagram: SolutionFlowDiagram | None = None
    validation_report: ValidationReport | None = None
    design_partner_plan: DesignPartnerPlan | None = None
    system_design: SystemDesignOutput | None = None
    solid_report: SOLIDComplianceReport | None = None
    pattern_report: PatternRecommendationReport | None = None
    quality_report: QualityAssessmentReport | None = None
    artifact_refs: dict[str, list[str]] = Field(default_factory=dict)
    error: str | None = None

    model_config = {"arbitrary_types_allowed": True}


class PipelineExecutionError(RuntimeError):
    """Raised when a critical pipeline stage cannot complete."""

    def __init__(self, stage: ArchitectureStage, message: str) -> None:
        self.stage = stage
        self.message = message
        super().__init__(f"Pipeline stage '{stage.value}' failed: {message}")


class ArchitecturePipelineOrchestrator:
    """Executes the canonical architecture agent DAG for an :class:`ArchitectureJob`.

    Agents can be replaced via the ``agents`` and ``design_partners`` mappings,
    which makes the orchestrator fully testable with mocks. Any agent exposing an
    async (or sync) ``run``/``select``/``analyze``/``recommend``/``assess`` method
    compatible with :class:`PipelineContext` can be plugged in.
    """

    def __init__(
        self,
        llm: BaseLLMProvider | None = None,
        *,
        agents: Mapping[str, Any] | None = None,
        design_partners: Mapping[str, Any] | None = None,
        config: PipelineConfiguration | None = None,
        dag: PipelineDAG | None = None,
    ) -> None:
        self._llm = llm
        self._config = config or PipelineConfiguration()
        self._dag = dag or build_default_pipeline_dag()

        self._agents: dict[str, Any] = self._default_agents(llm)
        self._design_partners: dict[str, Any] = self._default_design_partners(llm)

        for key, agent in (agents or {}).items():
            normalized = self._normalize_agent_key(key)
            if normalized == "design_partners" and isinstance(agent, Mapping):
                self._design_partners.update(agent)
            else:
                self._agents[normalized] = agent

        self._design_partners.update(design_partners or {})

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def dag(self) -> PipelineDAG:
        return self._dag

    @property
    def config(self) -> PipelineConfiguration:
        return self._config

    @property
    def agents(self) -> dict[str, Any]:
        return dict(self._agents)

    @property
    def design_partners(self) -> dict[str, Any]:
        return dict(self._design_partners)

    async def execute(self, job: ArchitectureJob) -> PipelineResult:
        """Execute every stage of the architecture pipeline for ``job``."""
        started_at = time.perf_counter()
        log = PipelineExecutionLog(
            job_id=job.job_id,
            status=PipelineStatus.PENDING,
            started_at=started_at,
        )
        ctx = PipelineContext(session_id=job.session_id or str(uuid.uuid4()))
        ctx.metadata.update(job.metadata)
        ctx.metadata["job_id"] = job.job_id
        ctx.metadata["pipeline_configuration"] = job.configuration.model_dump()

        try:
            log.status = PipelineStatus.RUNNING
            await self._run_stage(
                log,
                ArchitectureStage.REQUIREMENTS_PARSE,
                BUSINESS_OBJECTIVE_PARSER,
                lambda: self._parse(ctx, job),
            )
            await self._run_stage(
                log,
                ArchitectureStage.SOLUTION_STRATEGY,
                SOLUTION_DECISION_ENGINE,
                lambda: self._decide(ctx),
            )
            await self._run_stage(
                log,
                ArchitectureStage.FLOW_DIAGRAM,
                SOLUTION_FLOW_DIAGRAM,
                lambda: self._generate_diagram(ctx),
            )
            await self._validate_with_re_evaluation(ctx, log)

            design_entry = await self._run_stage(
                log,
                ArchitectureStage.DESIGN_PARTNER,
                f"{ARCHITECTURE_PATTERN_SELECTOR} -> design_partners",
                lambda: self._run_design_stage(ctx),
            )
            partner_errors = ctx.metadata.get("design_partner_errors")
            if partner_errors:
                design_entry.detail = "; ".join(partner_errors)

            await self._run_quality_layer(ctx, log)
        except PipelineExecutionError as exc:
            log.error = str(exc)
            log.status = PipelineStatus.FAILED
        except Exception as exc:  # noqa: BLE001 - surface unexpected failures in the result
            log.error = f"{type(exc).__name__}: {exc}"
            log.status = PipelineStatus.FAILED
        finally:
            log.finished_at = time.perf_counter()
            if log.status not in (PipelineStatus.COMPLETED, PipelineStatus.FAILED):
                log.status = (
                    PipelineStatus.FAILED
                    if log.failed_stages()
                    else PipelineStatus.COMPLETED
                )
            elif log.status == PipelineStatus.COMPLETED and log.failed_stages():
                log.status = PipelineStatus.FAILED
            if log.error is None and log.failed_stages():
                failed = next(
                    entry
                    for entry in log.entries
                    if entry.status == StageExecutionStatus.FAILED
                )
                log.error = failed.error

        return self._build_result(job, ctx, log)

    async def run(self, job: ArchitectureJob) -> PipelineResult:
        """Alias for :meth:`execute`."""
        return await self.execute(job)

    # ------------------------------------------------------------------
    # Stage operations
    # ------------------------------------------------------------------

    async def _parse(self, ctx: PipelineContext, job: ArchitectureJob) -> list[str]:
        agent = self._agents[BUSINESS_OBJECTIVE_PARSER]
        ctx.add_turn("user", job.objective)
        result = await self._call(agent, "run", ctx)
        if result is _MISSING or ctx.requirements is None:
            fallback = await self._call(agent, "parse", job.objective, ctx)
            if fallback is not _MISSING:
                result = fallback
        if isinstance(result, ArchitectureRequirements):
            ctx.store_requirements(result)
        if ctx.requirements is None:
            raise ValueError("Business objective parser did not produce requirements.")
        return [f"requirements:{ctx.session_id}"]

    async def _decide(
        self,
        ctx: PipelineContext,
        gap_context: str | None = None,
    ) -> list[str]:
        agent = self._agents[SOLUTION_DECISION_ENGINE]
        if gap_context:
            ctx.metadata["re_evaluation_context"] = gap_context
            result = await self._call(agent, "reevaluate", ctx, gap_context)
        else:
            result = await self._call(agent, "run", ctx)

        if result is _MISSING:
            result = await self._call(agent, "decide", ctx.requirements)

        if isinstance(result, SolutionArchitectureDecision):
            ctx.decision = result
        if ctx.decision is None:
            raise ValueError("Solution decision engine did not produce a decision.")
        return [f"decision:{ctx.decision.decision_id}"]

    async def _generate_diagram(self, ctx: PipelineContext) -> list[str]:
        agent = self._agents[SOLUTION_FLOW_DIAGRAM]
        result = await self._call(agent, "run", ctx)
        if result is _MISSING:
            result = await self._call(agent, "generate", ctx.decision)
        if isinstance(result, SolutionFlowDiagram):
            ctx.diagram = result
        if ctx.diagram is None:
            raise ValueError("Solution flow diagram agent did not produce a diagram.")
        return [f"diagram:{ctx.diagram.diagram_id}"]

    async def _validate(self, ctx: PipelineContext) -> list[str]:
        agent = self._agents[SOLUTION_VALIDATION]
        result = await self._call(agent, "run", ctx)
        if result is _MISSING:
            result = await self._call(
                agent,
                "validate",
                ctx.requirements,
                ctx.diagram,
                ctx.decision,
            )
        if isinstance(result, ValidationReport):
            ctx.metadata["validation_report"] = result
        report = ctx.metadata.get("validation_report")
        if report is None:
            raise ValueError("Solution validation agent did not produce a report.")
        return [f"validation_report:{self._identifier(report)}"]

    async def _select_partners(self, ctx: PipelineContext) -> list[str]:
        agent = self._agents[ARCHITECTURE_PATTERN_SELECTOR]
        result = await self._call(agent, "select", ctx.decision, ctx.requirements)
        if result is _MISSING:
            result = await self._call(agent, "run", ctx)
        if isinstance(result, DesignPartnerPlan):
            ctx.metadata["design_partner_plan"] = result
        plan = ctx.metadata.get("design_partner_plan")
        if isinstance(plan, DesignPartnerPlan):
            return [f"design_partner_plan:{plan.plan_id}"]
        return ["design_partner_plan"]

    async def _run_design_stage(self, ctx: PipelineContext) -> list[str]:
        """Select design partners, then run every selected partner concurrently."""
        refs = await self._select_partners(ctx)
        refs.extend(await self._run_design_partners(ctx))
        return refs

    async def _run_design_partners(self, ctx: PipelineContext) -> list[str]:
        partner_names = self._resolve_partner_names(ctx)

        if not partner_names:
            orchestrator = self._agents.get(DESIGN_PARTNER_ORCHESTRATOR)
            if orchestrator is not None:
                result = await self._call(orchestrator, "run", ctx)
                if isinstance(result, PipelineContext):
                    ctx.system_design = result.system_design
                if ctx.system_design is None:
                    raise ValueError("Design partner orchestrator did not produce a design.")
                return [f"system_design:{ctx.system_design.design_id}"]

            partner_names = [self._default_partner_name(ctx)]

        async def run_partner(name: str) -> tuple[str, PipelineContext]:
            agent = self._design_partners.get(name)
            if agent is None:
                raise KeyError(f"No design partner registered for '{name}'.")
            partner_ctx = self._clone_context(ctx)
            result = await self._call(agent, "run", partner_ctx)
            if isinstance(result, PipelineContext):
                partner_ctx = result
            return name, partner_ctx

        raw_results = await asyncio.gather(
            *(run_partner(name) for name in partner_names),
            return_exceptions=True,
        )

        successes: list[tuple[str, PipelineContext]] = []
        errors: list[str] = []
        for name, result in zip(partner_names, raw_results):
            if isinstance(result, Exception):
                errors.append(f"{name}: {type(result).__name__}: {result}")
            else:
                successes.append(result)

        ctx.metadata["design_partner_errors"] = errors
        if not successes:
            raise PipelineExecutionError(
                ArchitectureStage.DESIGN_PARTNER,
                "; ".join(errors) or "All selected design partners failed.",
            )

        merged = self._merge_system_designs(ctx, successes)
        ctx.system_design = merged
        refs = [f"system_design:{merged.design_id}"]
        refs.extend(f"design_partner:{name}" for name, _ in successes)
        return refs

    async def _run_solid(self, ctx: PipelineContext) -> list[str]:
        agent = self._agents[SOLID_ENFORCER]
        result = await self._call(agent, "analyze", ctx)
        if result is _MISSING:
            result = await self._call(agent, "run", ctx)
        if isinstance(result, SOLIDComplianceReport):
            ctx.metadata["solid_compliance_report"] = result
        report = ctx.metadata.get("solid_compliance_report")
        return [f"solid_report:{self._identifier(report)}"] if report else ["solid_report"]

    async def _run_pattern_recommender(self, ctx: PipelineContext) -> list[str]:
        agent = self._agents[DESIGN_PATTERN_RECOMMENDER]
        solid_report = ctx.metadata.get("solid_compliance_report")
        result = await self._call(agent, "recommend", ctx, solid_report=solid_report)
        if result is _MISSING:
            result = await self._call(agent, "run", ctx)
        if isinstance(result, PatternRecommendationReport):
            ctx.metadata["pattern_recommendation_report"] = result
        report = ctx.metadata.get("pattern_recommendation_report")
        return [f"pattern_report:{self._identifier(report)}"] if report else ["pattern_report"]

    async def _run_quality(self, ctx: PipelineContext) -> list[str]:
        agent = self._agents[QUALITY_ASSESSMENT]
        result = await self._call(
            agent,
            "assess",
            ctx,
            solid_report=ctx.metadata.get("solid_compliance_report"),
            pattern_report=ctx.metadata.get("pattern_recommendation_report"),
        )
        if result is _MISSING:
            result = await self._call(agent, "run", ctx)
        if isinstance(result, QualityAssessmentReport):
            ctx.metadata["quality_assessment_report"] = result
        report = ctx.metadata.get("quality_assessment_report")
        return [f"quality_report:{self._identifier(report)}"] if report else ["quality_report"]

    async def _run_quality_layer(
        self,
        ctx: PipelineContext,
        log: PipelineExecutionLog,
    ) -> None:
        """Run SOLID + pattern recommendation concurrently, then quality assessment."""
        solid_entry, pattern_entry = await asyncio.gather(
            self._run_stage(
                log,
                ArchitectureStage.SOLID_ANALYSIS,
                SOLID_ENFORCER,
                lambda: self._run_solid(ctx),
                critical=False,
                record=False,
            ),
            self._run_stage(
                log,
                ArchitectureStage.PATTERN_RECOMMENDATION,
                DESIGN_PATTERN_RECOMMENDER,
                lambda: self._run_pattern_recommender(ctx),
                critical=False,
                record=False,
            ),
        )
        log.add_entry(solid_entry)
        log.add_entry(pattern_entry)

        await self._run_stage(
            log,
            ArchitectureStage.QUALITY_ASSESSMENT,
            QUALITY_ASSESSMENT,
            lambda: self._run_quality(ctx),
            critical=False,
        )

    async def _validate_with_re_evaluation(
        self,
        ctx: PipelineContext,
        log: PipelineExecutionLog,
    ) -> None:
        log.status = PipelineStatus.AWAITING_VALIDATION
        await self._run_stage(
            log,
            ArchitectureStage.VALIDATION,
            SOLUTION_VALIDATION,
            lambda: self._validate(ctx),
        )
        log.status = PipelineStatus.RUNNING

        attempt = 1
        while (
            self._validation_blocked(ctx.metadata.get("validation_report"))
            and attempt <= self._config.max_validation_retries
        ):
            attempt += 1
            log.re_evaluation_count += 1
            log.status = PipelineStatus.RE_EVALUATING

            report = ctx.metadata.get("validation_report")
            gap_context = self._gap_context(report)
            ctx.metadata["validation_gap_context"] = gap_context
            ctx.decision = None
            ctx.diagram = None
            ctx.metadata.pop("validation_report", None)

            await self._run_stage(
                log,
                ArchitectureStage.SOLUTION_STRATEGY,
                SOLUTION_DECISION_ENGINE,
                lambda: self._decide(ctx, gap_context=gap_context),
                attempt=attempt,
            )
            await self._run_stage(
                log,
                ArchitectureStage.FLOW_DIAGRAM,
                SOLUTION_FLOW_DIAGRAM,
                lambda: self._generate_diagram(ctx),
                attempt=attempt,
            )
            log.status = PipelineStatus.AWAITING_VALIDATION
            await self._run_stage(
                log,
                ArchitectureStage.VALIDATION,
                SOLUTION_VALIDATION,
                lambda: self._validate(ctx),
                attempt=attempt,
            )
            log.status = PipelineStatus.RUNNING

        if (
            self._config.fail_on_unresolved_validation
            and self._validation_blocked(ctx.metadata.get("validation_report"))
        ):
            raise PipelineExecutionError(
                ArchitectureStage.VALIDATION,
                "Validation still reports blockers after re-evaluation.",
            )

    # ------------------------------------------------------------------
    # Stage logging
    # ------------------------------------------------------------------

    async def _run_stage(
        self,
        log: PipelineExecutionLog,
        stage: ArchitectureStage,
        agent_name: str,
        operation: Callable[[], Awaitable[list[str]]],
        *,
        attempt: int = 1,
        critical: bool = True,
        record: bool = True,
    ) -> StageExecutionEntry:
        entry = StageExecutionEntry(
            stage=stage,
            status=StageExecutionStatus.EXECUTED,
            agent_name=agent_name,
            attempt=attempt,
            started_at=time.perf_counter(),
        )
        try:
            entry.artifact_refs = list(await operation())
        except Exception as exc:  # noqa: BLE001 - recorded in the execution log
            entry.status = StageExecutionStatus.FAILED
            entry.error = f"{type(exc).__name__}: {exc}"
            entry.detail = entry.error
            self._finish_entry(entry)
            if record:
                log.add_entry(entry)
            if critical or self._config.fail_fast:
                raise PipelineExecutionError(stage, entry.error) from exc
            return entry

        self._finish_entry(entry)
        if record:
            log.add_entry(entry)
        return entry

    @staticmethod
    def _finish_entry(entry: StageExecutionEntry) -> StageExecutionEntry:
        entry.finished_at = time.perf_counter()
        entry.duration_seconds = round(entry.finished_at - entry.started_at, 6)
        return entry

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    async def _call(agent: Any, method_name: str, *args: Any, **kwargs: Any) -> Any:
        method = getattr(agent, method_name, None)
        if not callable(method):
            return _MISSING
        result = method(*args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result

    @staticmethod
    def _normalize_agent_key(key: str) -> str:
        if isinstance(key, Enum):
            key = key.value
        key = str(key)
        return _AGENT_KEY_ALIASES.get(key, key)

    @staticmethod
    def _identifier(obj: Any) -> str:
        for attribute in (
            "report_id",
            "decision_id",
            "diagram_id",
            "design_id",
            "plan_id",
            "id",
        ):
            value = getattr(obj, attribute, None)
            if value:
                return str(value)
        return ""

    @staticmethod
    def _validation_blocked(report: Any) -> bool:
        if report is None:
            return False
        if getattr(report, "re_evaluation_required", False):
            return True
        if getattr(report, "passed", True) is False:
            return True
        for collection in ("gaps", "anti_pattern_violations"):
            for item in getattr(report, collection, []) or []:
                severity = getattr(item, "severity", None)
                if getattr(severity, "value", severity) == "blocker":
                    return True
        return False

    @staticmethod
    def _gap_context(report: Any) -> str:
        if report is None:
            return "Validation reported blockers without additional context."
        context = getattr(report, "re_evaluation_context", "") or ""
        if context:
            return context
        corrections = getattr(report, "recommended_corrections", []) or []
        if corrections:
            return "; ".join(corrections)
        return "Validation reported blockers that require the solution to be re-evaluated."

    def _resolve_partner_names(self, ctx: PipelineContext) -> list[str]:
        if self._config.selected_partners:
            return list(self._config.selected_partners)

        plan = ctx.metadata.get("design_partner_plan")
        if isinstance(plan, DesignPartnerPlan) and plan.selected_partners:
            return [activation.partner_name for activation in plan.selected_partners]

        return []

    @staticmethod
    def _default_partner_name(ctx: PipelineContext) -> str:
        pattern = ctx.decision.primary_pattern if ctx.decision else None
        if pattern is not None:
            return _PATTERN_TO_PARTNER.get(pattern.pattern, MONOLITH_DESIGN_PARTNER)
        return MONOLITH_DESIGN_PARTNER

    @staticmethod
    def _clone_context(ctx: PipelineContext) -> PipelineContext:
        clone = PipelineContext(session_id=ctx.session_id)
        clone.requirements = ctx.requirements
        clone.decision = ctx.decision
        clone.diagram = ctx.diagram
        clone.execution_scope = ctx.execution_scope
        clone.workflow_output = ctx.workflow_output
        clone.conversation_history = list(ctx.conversation_history)
        clone.metadata = dict(ctx.metadata)
        return clone

    @staticmethod
    def _merge_system_designs(
        ctx: PipelineContext,
        results: list[tuple[str, PipelineContext]],
    ) -> SystemDesignOutput:
        decision_id = ctx.decision.decision_id if ctx.decision else ""
        merged = SystemDesignOutput(decision_id=decision_id)
        active_partners: list[str] = []

        for name, partner_ctx in results:
            design = partner_ctx.system_design
            if design is None:
                continue
            active_partners.append(design.active_partner or name)
            for field in _DESIGN_FIELDS:
                value = getattr(design, field, None)
                if value is not None:
                    setattr(merged, field, value)

        merged.active_partner = ",".join(dict.fromkeys(active_partners))
        return merged

    def _build_result(
        self,
        job: ArchitectureJob,
        ctx: PipelineContext,
        log: PipelineExecutionLog,
    ) -> PipelineResult:
        refs: dict[str, list[str]] = {}
        for entry in log.entries:
            refs.setdefault(entry.stage.value, []).extend(entry.artifact_refs)

        return PipelineResult(
            job_id=job.job_id,
            status=log.status,
            log=log,
            context=ctx,
            requirements=ctx.requirements,
            decision=ctx.decision,
            diagram=ctx.diagram,
            validation_report=ctx.metadata.get("validation_report"),
            design_partner_plan=ctx.metadata.get("design_partner_plan"),
            system_design=ctx.system_design,
            solid_report=ctx.metadata.get("solid_compliance_report"),
            pattern_report=ctx.metadata.get("pattern_recommendation_report"),
            quality_report=ctx.metadata.get("quality_assessment_report"),
            artifact_refs=refs,
            error=log.error,
        )

    # ------------------------------------------------------------------
    # Default agent wiring
    # ------------------------------------------------------------------

    @staticmethod
    def _default_agents(llm: BaseLLMProvider | None) -> dict[str, Any]:
        return {
            BUSINESS_OBJECTIVE_PARSER: BusinessObjectiveParserAgent(llm),
            SOLUTION_DECISION_ENGINE: SolutionArchitectureDecisionEngine(llm),
            SOLUTION_FLOW_DIAGRAM: SolutionFlowDiagramAgent(llm),
            SOLUTION_VALIDATION: SolutionArchitectureValidationAgent(llm),
            ARCHITECTURE_PATTERN_SELECTOR: ArchitecturePatternSelector(),
            DESIGN_PARTNER_ORCHESTRATOR: DesignPartnerOrchestrator(llm),
            SOLID_ENFORCER: SOLIDPrinciplesEnforcerAgent(llm),
            DESIGN_PATTERN_RECOMMENDER: DesignPatternRecommenderAgent(llm),
            QUALITY_ASSESSMENT: ArchitectureQualityAssessmentAgent(llm),
        }

    @staticmethod
    def _default_design_partners(llm: BaseLLMProvider | None) -> dict[str, Any]:
        return {
            MICROSERVICES_DESIGN_PARTNER: MicroservicesDesignPartnerAgent(llm),
            HEXAGONAL_DESIGN_PARTNER: HexagonalDesignPartnerAgent(llm),
            MONOLITH_DESIGN_PARTNER: MonolithDesignPartnerAgent(llm),
            MONOLITH_ARCHITECTURE_DESIGN_PARTNER: MonolithArchitectureDesignPartnerAgent(llm),
        }
