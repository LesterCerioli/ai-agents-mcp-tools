
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from app.architecture.pipeline_orchestrator import (
    ArchitectureJob,
    ArchitecturePipelineOrchestrator,
    PipelineConfiguration,
    PipelineNode,
    build_default_pipeline_dag,
)
from app.architecture.schemas.design_partner_plan import (
    DesignPartnerPlan,
    PartnerActivation,
    PartnerConfiguration,
    SelectionRationale,
)
from app.architecture.schemas.design_patterns import PatternRecommendationReport
from app.architecture.schemas.feedback import (
    ArchitectureStage,
    PipelineStatus,
    StageExecutionStatus,
)
from app.architecture.schemas.quality_assessment import QualityAssessmentReport
from app.architecture.schemas.requirements import (
    ArchitectureRequirements,
    DomainBoundariesRequirement,
    SpecificationStatus,
)
from app.architecture.schemas.solid import SOLIDComplianceReport
from app.architecture.schemas.solution import (
    ArchitectureGap,
    ArchitectureLayer,
    ArchitecturePattern,
    ComponentType,
    DecisionComponent,
    DiagramView,
    IssueSeverity,
    SolutionArchitectureDecision,
    SolutionFlowDiagram,
    SolutionPattern,
    ValidationReport,
)
from app.architecture.schemas.system_design import SystemDesignOutput


# ---------------------------------------------------------------------------
# Fixtures / test doubles
# ---------------------------------------------------------------------------


def _requirements() -> ArchitectureRequirements:
    return ArchitectureRequirements(
        raw_input="Build a test platform",
        overall_confidence=0.9,
        domain_boundaries=DomainBoundariesRequirement(
            status=SpecificationStatus.SPECIFIED,
            primary_domain="test",
            confidence=0.9,
        ),
    )


def _decision() -> SolutionArchitectureDecision:
    return SolutionArchitectureDecision(
        domain="test",
        patterns=[
            SolutionPattern(
                pattern=ArchitecturePattern.MONOLITH,
                rationale="Test decision",
                confidence=0.9,
                is_primary=True,
            )
        ],
        components=[
            DecisionComponent(
                name="API Gateway",
                type=ComponentType.GATEWAY,
                layer=ArchitectureLayer.APPLICATION,
                responsibility="Entry point",
            )
        ],
        decision_confidence=0.9,
    )


def _diagram(decision: SolutionArchitectureDecision) -> SolutionFlowDiagram:
    view = DiagramView(mermaid="graph TD", nodes=[], edges=[])
    return SolutionFlowDiagram(
        decision_id=decision.decision_id,
        context_view=view,
        container_view=view,
        component_view=view,
    )


def _passing_report(decision_id: str = "") -> ValidationReport:
    return ValidationReport(
        decision_id=decision_id,
        passed=True,
        re_evaluation_required=False,
    )


def _blocking_report(decision_id: str = "") -> ValidationReport:
    return ValidationReport(
        decision_id=decision_id,
        passed=False,
        gaps=[
            ArchitectureGap(
                description="Missing cache layer for high-scale requirement.",
                severity=IssueSeverity.BLOCKER,
                dimension="scalability",
                recommended_correction="Add a Redis cache layer.",
            )
        ],
        re_evaluation_required=True,
        re_evaluation_context="Add a Redis cache layer before the primary database.",
    )


def _plan(decision_id: str, partner_names: list[str]) -> DesignPartnerPlan:
    return DesignPartnerPlan(
        decision_id=decision_id,
        selected_partners=[
            PartnerActivation(
                partner_name=name,
                activation_order=index + 1,
                configuration=PartnerConfiguration(partner_name=name),
                rationale=f"Selected {name}",
            )
            for index, name in enumerate(partner_names)
        ],
        is_hybrid=len(partner_names) > 1,
        rationale=SelectionRationale(summary="Test plan"),
    )


class ParserMock:
    def __init__(self) -> None:
        self.calls = 0

    async def run(self, ctx: Any) -> Any:
        self.calls += 1
        ctx.requirements = _requirements()
        return ctx


class DecisionMock:
    def __init__(self) -> None:
        self.calls = 0
        self.reevaluate_calls = 0
        self.gap_contexts: list[str] = []

    async def run(self, ctx: Any) -> Any:
        self.calls += 1
        ctx.decision = _decision()
        return ctx

    async def reevaluate(self, ctx: Any, gap_context: str) -> Any:
        self.reevaluate_calls += 1
        self.gap_contexts.append(gap_context)
        ctx.decision = _decision()
        return ctx


class FlowMock:
    def __init__(self) -> None:
        self.calls = 0

    async def run(self, ctx: Any) -> Any:
        self.calls += 1
        ctx.diagram = _diagram(ctx.decision)
        return ctx


class ValidationMock:
    def __init__(self, reports: list[ValidationReport]) -> None:
        self._reports = reports
        self.calls = 0

    async def run(self, ctx: Any) -> Any:
        index = min(self.calls, len(self._reports) - 1)
        ctx.metadata["validation_report"] = self._reports[index]
        self.calls += 1
        return ctx


class SelectorMock:
    def __init__(self, partner_names: list[str]) -> None:
        self._partner_names = partner_names
        self.calls = 0

    def select(self, decision: Any, requirements: Any) -> DesignPartnerPlan:
        self.calls += 1
        return _plan(decision.decision_id, self._partner_names)


class PartnerMock:
    def __init__(self, name: str, delay: float = 0.0, fail: bool = False) -> None:
        self.name = name
        self.delay = delay
        self.fail = fail
        self.calls = 0
        self.started_at = 0.0
        self.finished_at = 0.0

    async def run(self, ctx: Any) -> Any:
        self.calls += 1
        self.started_at = time.perf_counter()
        await asyncio.sleep(self.delay)
        self.finished_at = time.perf_counter()
        if self.fail:
            raise RuntimeError(f"{self.name} exploded")
        ctx.system_design = SystemDesignOutput(
            decision_id=ctx.decision.decision_id,
            active_partner=self.name,
        )
        return ctx


class SolidMock:
    def __init__(self, delay: float = 0.0, fail: bool = False) -> None:
        self.delay = delay
        self.fail = fail
        self.calls = 0

    async def analyze(self, ctx: Any) -> SOLIDComplianceReport:
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("SOLID analysis exploded")
        return SOLIDComplianceReport(analysis_summary="ok")


class PatternMock:
    def __init__(self, delay: float = 0.0, fail: bool = False) -> None:
        self.delay = delay
        self.fail = fail
        self.calls = 0
        self.received_solid_report: Any = None

    async def recommend(
        self,
        ctx: Any,
        solid_report: SOLIDComplianceReport | None = None,
    ) -> PatternRecommendationReport:
        self.calls += 1
        self.received_solid_report = solid_report
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("pattern recommendation exploded")
        return PatternRecommendationReport(analysis_summary="ok")


class QualityMock:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0
        self.received_solid_report: Any = None
        self.received_pattern_report: Any = None

    async def assess(
        self,
        ctx: Any,
        solid_report: SOLIDComplianceReport | None = None,
        pattern_report: PatternRecommendationReport | None = None,
    ) -> QualityAssessmentReport:
        self.calls += 1
        self.received_solid_report = solid_report
        self.received_pattern_report = pattern_report
        if self.fail:
            raise RuntimeError("quality assessment exploded")
        return QualityAssessmentReport(analysis_summary="ok", overall_health_score=80.0)


def _build_orchestrator(
    *,
    validation: ValidationMock,
    selector: SelectorMock,
    partners: dict[str, PartnerMock],
    solid: SolidMock | None = None,
    pattern: PatternMock | None = None,
    quality: QualityMock | None = None,
    decision: DecisionMock | None = None,
    config: PipelineConfiguration | None = None,
) -> tuple[ArchitecturePipelineOrchestrator, DecisionMock]:
    decision = decision or DecisionMock()
    orchestrator = ArchitecturePipelineOrchestrator(
        agents={
            "business_objective_parser": ParserMock(),
            "solution_decision_engine": decision,
            "solution_flow_diagram": FlowMock(),
            "solution_validation": validation,
            "architecture_pattern_selector": selector,
            "solid_enforcer": solid or SolidMock(),
            "design_pattern_recommender": pattern or PatternMock(),
            "quality_assessment": quality or QualityMock(),
        },
        design_partners=partners,
        config=config,
    )
    return orchestrator, decision


# ---------------------------------------------------------------------------
# DAG tests
# ---------------------------------------------------------------------------


def test_default_dag_is_acyclic_and_ordered() -> None:
    dag = build_default_pipeline_dag()

    assert dag.has_cycle() is False
    order = dag.topological_order()
    assert order.index(PipelineNode.BUSINESS_OBJECTIVE_PARSER) < order.index(
        PipelineNode.SOLUTION_DECISION_ENGINE
    )
    assert order.index(PipelineNode.SOLUTION_DECISION_ENGINE) < order.index(
        PipelineNode.SOLUTION_FLOW_DIAGRAM
    )
    assert order.index(PipelineNode.SOLUTION_FLOW_DIAGRAM) < order.index(
        PipelineNode.SOLUTION_VALIDATION
    )
    assert order.index(PipelineNode.SOLUTION_VALIDATION) < order.index(
        PipelineNode.ARCHITECTURE_PATTERN_SELECTOR
    )
    assert order.index(PipelineNode.ARCHITECTURE_PATTERN_SELECTOR) < order.index(
        PipelineNode.DESIGN_PARTNER
    )
    assert order.index(PipelineNode.DESIGN_PARTNER) < order.index(
        PipelineNode.SOLID_ENFORCER
    )
    assert order.index(PipelineNode.DESIGN_PARTNER) < order.index(
        PipelineNode.DESIGN_PATTERN_RECOMMENDER
    )
    assert order.index(PipelineNode.SOLID_ENFORCER) < order.index(
        PipelineNode.QUALITY_ASSESSMENT
    )
    assert order.index(PipelineNode.DESIGN_PATTERN_RECOMMENDER) < order.index(
        PipelineNode.QUALITY_ASSESSMENT
    )


# ---------------------------------------------------------------------------
# Scenario 1 — happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_happy_path_runs_all_stages_in_order_with_parallel_branches() -> None:
    validation = ValidationMock([_passing_report()])
    selector = SelectorMock(["microservices_design_partner", "hexagonal_design_partner"])
    partners = {
        "microservices_design_partner": PartnerMock("microservices_design_partner", delay=0.12),
        "hexagonal_design_partner": PartnerMock("hexagonal_design_partner", delay=0.12),
    }
    solid = SolidMock(delay=0.12)
    pattern = PatternMock(delay=0.12)
    quality = QualityMock()
    orchestrator, decision = _build_orchestrator(
        validation=validation,
        selector=selector,
        partners=partners,
        solid=solid,
        pattern=pattern,
        quality=quality,
    )

    result = await orchestrator.execute(ArchitectureJob(objective="Build a test platform"))

    assert result.status == PipelineStatus.COMPLETED
    assert decision.calls == 1
    assert validation.calls == 1
    assert solid.calls == 1
    assert pattern.calls == 1
    assert quality.calls == 1
    assert all(partner.calls == 1 for partner in partners.values())

    executed = result.log.executed_stages()
    assert executed == [
        ArchitectureStage.REQUIREMENTS_PARSE,
        ArchitectureStage.SOLUTION_STRATEGY,
        ArchitectureStage.FLOW_DIAGRAM,
        ArchitectureStage.VALIDATION,
        ArchitectureStage.DESIGN_PARTNER,
        ArchitectureStage.SOLID_ANALYSIS,
        ArchitectureStage.PATTERN_RECOMMENDATION,
        ArchitectureStage.QUALITY_ASSESSMENT,
    ]
    assert result.log.re_evaluation_count == 0

    design_entry = result.log.entries_for(ArchitectureStage.DESIGN_PARTNER)[0]
    assert design_entry.duration_seconds < 0.22
    assert design_entry.artifact_refs

    solid_entry = result.log.entries_for(ArchitectureStage.SOLID_ANALYSIS)[0]
    pattern_entry = result.log.entries_for(ArchitectureStage.PATTERN_RECOMMENDATION)[0]
    parallel_span = max(solid_entry.finished_at, pattern_entry.finished_at) - min(
        solid_entry.started_at, pattern_entry.started_at
    )
    assert parallel_span < 0.22
    assert solid_entry.artifact_refs
    assert pattern_entry.artifact_refs
    assert result.log.entries_for(ArchitectureStage.QUALITY_ASSESSMENT)[0].artifact_refs

    assert result.system_design is not None
    assert result.system_design.active_partner in {
        "microservices_design_partner",
        "hexagonal_design_partner",
        "microservices_design_partner,hexagonal_design_partner",
        "hexagonal_design_partner,microservices_design_partner",
    }
    assert result.quality_report is not None
    assert result.quality_report.overall_health_score == 80.0


# ---------------------------------------------------------------------------
# Scenario 2 — validation re-evaluation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_validation_blocker_triggers_exactly_one_re_evaluation() -> None:
    validation = ValidationMock([_blocking_report(), _passing_report()])
    selector = SelectorMock(["monolith_design_partner"])
    partners = {"monolith_design_partner": PartnerMock("monolith_design_partner")}
    orchestrator, decision = _build_orchestrator(
        validation=validation,
        selector=selector,
        partners=partners,
        config=PipelineConfiguration(max_validation_retries=1),
    )

    result = await orchestrator.execute(
        ArchitectureJob(objective="Build a compliance-sensitive platform")
    )

    assert result.status == PipelineStatus.COMPLETED
    assert result.log.re_evaluation_count == 1
    assert validation.calls == 2
    assert decision.reevaluate_calls == 1
    assert decision.gap_contexts == [
        "Add a Redis cache layer before the primary database."
    ]
    assert result.context.metadata["validation_gap_context"] == (
        "Add a Redis cache layer before the primary database."
    )

    decision_attempts = [
        entry.attempt
        for entry in result.log.entries_for(ArchitectureStage.SOLUTION_STRATEGY)
    ]
    validation_attempts = [
        entry.attempt for entry in result.log.entries_for(ArchitectureStage.VALIDATION)
    ]
    assert decision_attempts == [1, 2]
    assert validation_attempts == [1, 2]
    assert result.validation_report is not None
    assert result.validation_report.passed is True


# ---------------------------------------------------------------------------
# Scenario 3 — partial failure
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_partial_failure_continues_independent_stages_and_reports_failure() -> None:
    validation = ValidationMock([_passing_report()])
    selector = SelectorMock(["monolith_design_partner"])
    partners = {"monolith_design_partner": PartnerMock("monolith_design_partner")}
    solid = SolidMock()
    pattern = PatternMock(fail=True)
    quality = QualityMock()
    orchestrator, _ = _build_orchestrator(
        validation=validation,
        selector=selector,
        partners=partners,
        solid=solid,
        pattern=pattern,
        quality=quality,
    )

    result = await orchestrator.execute(ArchitectureJob(objective="Build a test platform"))

    assert result.status == PipelineStatus.FAILED
    assert result.error is not None
    assert "pattern recommendation exploded" in result.error

    pattern_entry = result.log.entries_for(ArchitectureStage.PATTERN_RECOMMENDATION)[0]
    assert pattern_entry.status == StageExecutionStatus.FAILED
    assert pattern_entry.error is not None

    assert result.log.entries_for(ArchitectureStage.SOLID_ANALYSIS)[0].status == (
        StageExecutionStatus.EXECUTED
    )
    assert result.log.entries_for(ArchitectureStage.QUALITY_ASSESSMENT)[0].status == (
        StageExecutionStatus.EXECUTED
    )
    assert quality.calls == 1
    assert quality.received_solid_report is not None
    assert quality.received_pattern_report is None
    assert result.solid_report is not None
    assert result.pattern_report is None
    assert result.quality_report is not None
