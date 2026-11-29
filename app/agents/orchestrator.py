
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, TYPE_CHECKING

from app.llm.bm25_index import SkillBM25Index
from app.skills.registry import SkillRegistry
from app.skills.base import SkillCategory, SkillDomain
from .base import BaseAgent, AgentResult, AgentContext
from .nextjs_agent import NextJSAgent
from .design_agent import DesignAgent
from .frontend_agent import FrontendAgent
from .vercel_agent import VercelAgent
from .backend_agent import BackendAgent
from .go_agent import GoAgent
from .diagnostic_agent import DiagnosticAgent
from .solid_agent import SOLIDPrinciplesEnforcerAgent
from .design_pattern_agent import DesignPatternRecommenderAgent
from .quality_assessment_agent import ArchitectureQualityAssessmentAgent
from .planning_agent import PlanningAgent

if TYPE_CHECKING:
    from app.llm.base import BaseLLMProvider

logger = logging.getLogger(__name__)


@dataclass
class SkillTask:
    """Represents a single skill execution task with dependency information."""
    id: str
    agent_name: str
    skill_name: str
    params: dict[str, Any]
    depends_on: list[str] = field(default_factory=list)
    priority: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecutionGraph:
    """Dependency graph for parallel skill execution."""
    tasks: dict[str, SkillTask] = field(default_factory=dict)
    
    def add_task(self, task: SkillTask) -> None:
        self.tasks[task.id] = task
    
    def get_ready_tasks(self, completed: set[str]) -> list[SkillTask]:
        """Get tasks whose dependencies are all completed."""
        ready = []
        for task in self.tasks.values():
            if task.id in completed:
                continue
            if all(dep in completed for dep in task.depends_on):
                ready.append(task)
        return sorted(ready, key=lambda t: -t.priority)
    
    def get_all_task_ids(self) -> set[str]:
        return set(self.tasks.keys())


@dataclass
class OrchestratorPlan:
    analysis: str
    tasks: list[dict[str, Any]] = field(default_factory=list)
    execution_graph: ExecutionGraph | None = None
    source: str = "bm25"  # "bm25", "grok", "hybrid"


class AgentOrchestrator:
    """
    Enhanced orchestrator with automatic skill delegation, parallel execution,
    and context-aware planning using LLM + BM25 hybrid approach.
    """

    def __init__(
        self,
        llm: "BaseLLMProvider | None" = None,
        go_llm: "BaseLLMProvider | None" = None,
        max_parallel: int = 4,
        use_llm_planning: bool = True,
    ):
        self.llm = llm
        self.go_llm = go_llm or llm
        self.max_parallel = max_parallel
        self.use_llm_planning = use_llm_planning and llm is not None
        
        self.agents: dict[str, BaseAgent] = {
            "nextjs": NextJSAgent(llm=llm),
            "design": DesignAgent(llm=llm),
            "frontend": FrontendAgent(llm=llm),
            "vercel": VercelAgent(llm=llm),
            "backend": BackendAgent(llm=llm),
            "go": GoAgent(llm=self.go_llm),
            "diagnostic": DiagnosticAgent(llm=llm),
            "solid": SOLIDPrinciplesEnforcerAgent(llm=llm),
            "design_patterns": DesignPatternRecommenderAgent(llm=llm),
            "quality_assessment": ArchitectureQualityAssessmentAgent(llm=llm),
            "planning": PlanningAgent(llm=llm),
        }
        
        # Build BM25 index for fast skill matching
        self._bm25 = SkillBM25Index()
        self._bm25.build(
            {agent_name: agent.available_skills for agent_name, agent in self.agents.items()}
        )
                
        self._skill_catalog = self._build_skill_catalog()

    def _build_skill_catalog(self) -> list[dict[str, Any]]:
        """Build a catalog of all skills with metadata for LLM planning."""
        skills = SkillRegistry.list_for_planner()
        catalog = []
        for skill in skills:
            catalog.append({
                "name": skill["name"],
                "description": skill["description"],
                "category": skill["category"],
                "agent": skill["category"],  # category maps to agent name
                "metadata": skill.get("metadata", {}),
                "parameters": skill.get("parameters", []),
            })
        return catalog

    def get_agent(self, name: str) -> BaseAgent:
        if name not in self.agents:
            raise KeyError(f"Unknown agent: {name}. Available: {list(self.agents.keys())}")
        return self.agents[name]

    async def plan(
        self,
        task: str,
        context: dict[str, Any] | None = None,
        project_files: list[dict[str, Any]] | None = None,
        project_type: str = "unknown",
    ) -> OrchestratorPlan:
        """
        Create an execution plan using hybrid LLM + BM25 approach.
        Automatically delegates to appropriate skills based on context.
        """
        context = context or {}
        project_files = project_files or []
        
        
        if self.use_llm_planning and self.llm:
            try:
                llm_plan = await self._llm_plan(task, context, project_files, project_type)
                if llm_plan and llm_plan.tasks:
                    logger.info(f"LLM planning succeeded with {len(llm_plan.tasks)} tasks")
                    return llm_plan
            except Exception as e:
                logger.warning(f"LLM planning failed, falling back to BM25: {e}")
        
        
        return await self._bm25_plan(task)

    async def _llm_plan(
        self,
        task: str,
        context: dict[str, Any],
        project_files: list[dict[str, Any]],
        project_type: str,
    ) -> OrchestratorPlan | None:
        """Use LLM to create an intelligent execution plan with dependencies."""
        from app.llm.grok_planner import GrokPlanner
        from app.llm.grok import GrokProvider
        
        
        if isinstance(self.llm, GrokProvider):
            planner = GrokPlanner(grok_provider=self.llm)
        else:
            
            planner = GenericLLMPlanner(llm=self.llm, skill_catalog=self._skill_catalog)
        
        execution_plan = await planner.create_plan(
            instruction=task,
            project_files=project_files,
            project_type=project_type,
            project_context=context,
        )
                
        tasks = []
        exec_graph = ExecutionGraph()
        
        for step in execution_plan.steps:
            task_id = f"step-{step.step}"
            skill_task = SkillTask(
                id=task_id,
                agent_name=step.skill.split(".")[0] if "." in step.skill else step.skill.split("_")[0],
                skill_name=step.skill,
                params=step.params,
                depends_on=[f"step-{d}" for d in step.depends_on],
                priority=step.confidence * 100,
                metadata={"reason": step.reason, "confidence": step.confidence},
            )
            tasks.append({
                "id": task_id,
                "agent": skill_task.agent_name,
                "skill": skill_task.skill_name,
                "params": skill_task.params,
                "depends_on": skill_task.depends_on,
                "priority": skill_task.priority,
            })
            exec_graph.add_task(skill_task)
        
        return OrchestratorPlan(
            analysis=execution_plan.analysis,
            tasks=tasks,
            execution_graph=exec_graph,
            source="grok" if isinstance(self.llm, GrokProvider) else "llm",
        )

    async def _bm25_plan(self, task: str) -> OrchestratorPlan:
        """Fallback BM25-based planning."""
        matches = self._bm25.search(task, top_k=8)
        if not matches:
            return OrchestratorPlan(
                analysis="No matching skills found.",
                tasks=[],
                source="bm25",
            )
        
        tasks = []
        exec_graph = ExecutionGraph()
        
        for i, match in enumerate(matches):
            task_id = f"task-{i}"
            skill_task = SkillTask(
                id=task_id,
                agent_name=match.agent_name,
                skill_name=match.skill_name,
                params={},
                depends_on=[f"task-{i-1}"] if i > 0 else [],
                priority=(len(matches) - i) * 10,
                metadata={"score": match.score, "description": match.description},
            )
            tasks.append({
                "id": task_id,
                "agent": match.agent_name,
                "skill": match.skill_name,
                "params": {},
                "depends_on": skill_task.depends_on,
                "priority": skill_task.priority,
            })
            exec_graph.add_task(skill_task)
        
        return OrchestratorPlan(
            analysis=f"BM25 matched {len(matches)} skill(s): {', '.join(m.skill_name for m in matches)}",
            tasks=tasks,
            execution_graph=exec_graph,
            source="bm25",
        )

    async def run(
        self,
        task: str,
        context: dict[str, Any] | None = None,
        project_files: list[dict[str, Any]] | None = None,
        project_type: str = "unknown",
        progress_callback: callable | None = None,
    ) -> "OrchestratorRunResult":
        """
        Execute the plan with parallel skill execution based on dependencies.
        Automatically delegates tasks to appropriate agents/skills.
        """
        plan = await self.plan(task, context, project_files, project_type)
        
        if not plan.tasks:
            return OrchestratorRunResult(
                plan=plan,
                agent_results=[],
                errors=["No tasks to execute"],
            )
        
        
        exec_graph = plan.execution_graph or self._build_execution_graph(plan.tasks)
                
        results = await self._execute_graph(
            exec_graph,
            progress_callback=progress_callback,
        )
        
        return OrchestratorRunResult(
            plan=plan,
            agent_results=results,
            errors=[r.error for r in results if r.error],
        )

    def _build_execution_graph(self, tasks: list[dict[str, Any]]) -> ExecutionGraph:
        """Build execution graph from task list."""
        exec_graph = ExecutionGraph()
        for task_spec in tasks:
            task_id = task_spec.get("id", f"task-{uuid.uuid4().hex[:8]}")
            skill_task = SkillTask(
                id=task_id,
                agent_name=task_spec.get("agent", ""),
                skill_name=task_spec.get("skill", ""),
                params=task_spec.get("params", {}),
                depends_on=task_spec.get("depends_on", []),
                priority=task_spec.get("priority", 0),
            )
            exec_graph.add_task(skill_task)
        return exec_graph

    async def _execute_graph(
        self,
        graph: ExecutionGraph,
        progress_callback: callable | None = None,
    ) -> list[AgentResult]:
        """
        Execute tasks in parallel respecting dependency graph.
        Uses asyncio semaphore to limit concurrency.
        """
        semaphore = asyncio.Semaphore(self.max_parallel)
        completed: set[str] = set()
        results: list[AgentResult] = []
        errors: list[str] = []
                
        task_outputs: dict[str, AgentResult] = {}
        
        async def execute_task(task: SkillTask) -> AgentResult:
            async with semaphore:
                agent = self.get_agent(task.agent_name)
                
                
                params = dict(task.params)
                for dep_id in task.depends_on:
                    if dep_id in task_outputs:
                        dep_result = task_outputs[dep_id]
                        # Pass artifacts and summary to dependent tasks
                        if "dependency_context" not in params:
                            params["dependency_context"] = {}
                        params["dependency_context"][dep_id] = {
                            "summary": dep_result.summary,
                            "artifacts": [a.filename for a in dep_result.all_artifacts],
                            "dependencies": dep_result.all_dependencies,
                        }
                
                try:
                    skill_result = await agent.execute_skill(task.skill_name, **params)
                    result = AgentResult(
                        success=skill_result.success,
                        summary=skill_result.summary,
                        skill_results=[skill_result],
                        agent_name=agent.name,
                        error=skill_result.error,
                    )
                except Exception as e:
                    result = AgentResult(
                        success=False,
                        summary=f"Execution failed: {e}",
                        skill_results=[],
                        agent_name=task.agent_name,
                        error=str(e),
                    )
                
                completed.add(task.id)
                task_outputs[task.id] = result
                results.append(result)
                
                if progress_callback:
                    await progress_callback(task, result, len(completed), len(graph.tasks))
                
                return result
        
        
        while len(completed) < len(graph.tasks):
            ready_tasks = graph.get_ready_tasks(completed)
            if not ready_tasks:
                # Check for circular dependencies or missing tasks
                remaining = graph.get_all_task_ids() - completed
                if remaining:
                    errors.append(f"Circular dependency or missing prerequisites for tasks: {remaining}")
                break
            
            
            await asyncio.gather(*[execute_task(task) for task in ready_tasks])
        
        return results

    async def run_skill(self, agent_name: str, skill_name: str, **params: Any) -> AgentResult:
        """Execute a single skill (backward compatible)."""
        agent = self.get_agent(agent_name)
        result = await agent.execute_skill(skill_name, **params)
        return AgentResult(
            success=result.success,
            summary=result.summary,
            skill_results=[result],
            agent_name=agent.name,
        )

    async def run_skills_parallel(
        self,
        skill_specs: list[dict[str, Any]],
        progress_callback: callable | None = None,
    ) -> list[AgentResult]:
        """
        Run multiple skills in parallel without dependency analysis.
        Useful for batch operations where skills are independent.
        """
        semaphore = asyncio.Semaphore(self.max_parallel)
        results: list[AgentResult] = []
        
        async def execute_spec(spec: dict[str, Any]) -> AgentResult:
            async with semaphore:
                agent_name = spec.get("agent", "")
                skill_name = spec.get("skill", "")
                params = spec.get("params", {})
                
                try:
                    agent = self.get_agent(agent_name)
                    skill_result = await agent.execute_skill(skill_name, **params)
                    return AgentResult(
                        success=skill_result.success,
                        summary=skill_result.summary,
                        skill_results=[skill_result],
                        agent_name=agent.name,
                        error=skill_result.error,
                    )
                except Exception as e:
                    return AgentResult(
                        success=False,
                        summary=f"Execution failed: {e}",
                        skill_results=[],
                        agent_name=agent_name,
                        error=str(e),
                    )
        
        tasks = [execute_spec(spec) for spec in skill_specs]
        results = await asyncio.gather(*tasks, return_exceptions=True)
                
        final_results = []
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                spec = skill_specs[i]
                final_results.append(AgentResult(
                    success=False,
                    summary=f"Execution failed: {result}",
                    skill_results=[],
                    agent_name=spec.get("agent", ""),
                    error=str(result),
                ))
            else:
                final_results.append(result)
                
                if progress_callback:
                    await progress_callback(spec, result, i + 1, len(skill_specs))
        
        return final_results

    def list_all_skills(self) -> dict[str, list[dict[str, Any]]]:
        return {
            agent_name: agent.available_skills
            for agent_name, agent in self.agents.items()
        }

    def get_skill_catalog(self) -> list[dict[str, Any]]:
        """Get the full skill catalog for external use."""
        return self._skill_catalog


@dataclass
class OrchestratorRunResult:
    plan: OrchestratorPlan
    agent_results: list[AgentResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return len(self.errors) == 0 and all(r.success for r in self.agent_results)

    @property
    def all_artifacts(self):
        return [art for result in self.agent_results for art in result.all_artifacts]

    @property
    def all_dependencies(self) -> list[str]:
        deps: set[str] = set()
        for r in self.agent_results:
            deps.update(r.all_dependencies)
        return sorted(deps)

    def summary(self) -> str:
        lines = [f"Plan: {self.plan.analysis} (source: {self.plan.source})", ""]
        for i, result in enumerate(self.agent_results, 1):
            status = "✓" if result.success else "✗"
            lines.append(f"{status} [{result.agent_name}] {result.summary}")
        if self.errors:
            lines.append("\nErrors:")
            lines.extend(f"  - {e}" for e in self.errors)
        if self.all_dependencies:
            lines.append(f"\nDependencies: {', '.join(self.all_dependencies)}")
        return "\n".join(lines)


class GenericLLMPlanner:
    """Generic LLM-based planner for non-Grok providers."""
    
    def __init__(self, llm: "BaseLLMProvider", skill_catalog: list[dict[str, Any]]):
        self.llm = llm
        self.skill_catalog = skill_catalog
    
    async def create_plan(
        self,
        instruction: str,
        project_files: list[dict[str, Any]],
        project_type: str,
        project_context: dict[str, Any] | None = None,
    ):
        from app.llm.grok_planner import ExecutionPlan, PlanStep
        
        # Build context similar to GrokPlanner
        context = self._build_context(instruction, project_files, project_type, project_context)
        
        try:
            plan_json = await self._call_llm(context)
            return self._parse_plan(plan_json, instruction)
        except Exception as e:
            logger.warning(f"Generic LLM planning failed: {e}")
            return None
    
    def _build_context(
        self,
        instruction: str,
        project_files: list[dict[str, Any]],
        project_type: str,
        project_context: dict[str, Any] | None,
    ) -> str:
        file_summary = []
        total_files = len(project_files)
        for f in project_files[:30]:
            path = f.get("path", "")
            content = f.get("content") or ""
            truncated = content[:1000] + ("..." if len(content) > 1000 else "")
            file_summary.append(f"- {path} ({len(content)} chars): {truncated}")
        
        files_text = "\n".join(file_summary) if file_summary else "(no files)"
        
        skill_summary = []
        for skill in self.skill_catalog[:50]:
            meta = skill.get("metadata", {})
            domain = meta.get("domain", "unknown")
            complexity = meta.get("complexity", "medium")
            inputs = meta.get("inputs", [])
            outputs = meta.get("outputs", [])
            prereqs = meta.get("prerequisites", [])
            tags = meta.get("tags", [])
            skill_summary.append(
                f"- {skill['name']} ({domain}/{complexity}): {skill['description'][:80]}"
                f" | inputs: {inputs} | outputs: {outputs} | prereqs: {prereqs} | tags: {tags}"
            )
        
        catalog_text = "\n".join(skill_summary)
        project_ctx_text = ""
        if project_context:
            project_ctx_text = f"\nProject Context: {json.dumps(project_context, ensure_ascii=False)[:500]}"
        
        return f"""You are an expert Technical Program Manager + Architect. Create an execution plan.

INSTRUCTION: {instruction}

PROJECT TYPE: {project_type}
TOTAL FILES: {total_files}{project_ctx_text}

PROJECT FILES (sample):
{files_text}

AVAILABLE SKILLS:
{catalog_text}

YOUR TASK:
1. Analyze the instruction and project context
2. Select the MINIMAL set of skills needed (max 8 steps)
3. Order them by dependencies (prerequisites first)
4. For each step, infer reasonable parameters from context
5. Return a JSON plan with steps ordered by dependency

OUTPUT FORMAT (JSON only, no markdown):
{{
  "analysis": "Brief analysis of what needs to be done",
  "steps": [
    {{
      "step": 1,
      "skill": "planning.analyze_requirements",
      "params": {{"source_files": ["kanban.txt"], "project_context": "..."}},
      "reason": "Extract requirements from kanban",
      "depends_on": [],
      "confidence": 0.9
    }},
    ...
  ]
}}

RULES:
- Use EXACT skill names from the catalog
- Max 8 steps
- Include prerequisites in depends_on
- Infer params from context (file paths, project type, etc.)
- If non-technical (kanban, planning, docs), prefer planning.* skills
- If technical (code, bugs, features), prefer code skills
- Confidence 0.0-1.0
"""

    async def _call_llm(self, context: str) -> str:
        from app.llm.base import LLMMessage
        
        system = """You are an expert Technical Program Manager. Create minimal, dependency-ordered execution plans using the provided skill catalog. Return ONLY valid JSON."""
        
        response = await self.llm.complete([
            LLMMessage(role="system", content=system),
            LLMMessage(role="user", content=context),
        ], max_tokens=3000, temperature=0.1)
        
        return response.content.strip()
    
    def _parse_plan(self, plan_json: str, instruction: str):
        from app.llm.grok_planner import ExecutionPlan, PlanStep
        import uuid
        
        cleaned = plan_json.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("```")[1]
            if cleaned.startswith("json"):
                cleaned = cleaned[4:]
        cleaned = cleaned.strip()
        
        data = json.loads(cleaned)
        
        steps = []
        for i, step_data in enumerate(data.get("steps", []), 1):
            step = PlanStep(
                step=i,
                skill=step_data.get("skill", ""),
                params=step_data.get("params", {}),
                reason=step_data.get("reason", ""),
                depends_on=step_data.get("depends_on", []),
                confidence=step_data.get("confidence", 0.8),
            )
            steps.append(step)
        
        total_duration = sum(
            self._estimate_step_duration(step.skill) for step in steps
        )
        
        return ExecutionPlan(
            plan_id=f"plan-{uuid.uuid4().hex[:8]}",
            analysis=data.get("analysis", f"Plan for: {instruction}"),
            steps=steps,
            total_estimated_duration=total_duration,
            metadata={"instruction": instruction},
        )
    
    def _estimate_step_duration(self, skill_name: str) -> int:
        for skill in self.skill_catalog:
            if skill["name"] == skill_name:
                return skill.get("metadata", {}).get("estimated_duration_seconds", 30)
        return 30
