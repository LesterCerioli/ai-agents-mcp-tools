import os
import platform
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from app.cli._version import CLI_VERSION
from app.cli.client import AgentsClient

app = typer.Typer(
    name="agents",
    help="Enterprise AI Agents CLI — generate production-ready projects from your terminal.",
    no_args_is_help=True,
)
console = Console()

_UPDATE_CHECK_FILE = Path.home() / ".agents-cli" / "update_check.json"
_UPDATE_CHECK_INTERVAL_SECONDS = 24 * 60 * 60  # once a day, to avoid extra latency on every run


def _get_platform_agent():
    if platform.system() == "Windows":
        from app.cli.platforms.windows import WindowsPlatformAgent
        return WindowsPlatformAgent()
    from app.cli.platforms.linux import LinuxPlatformAgent
    return LinuxPlatformAgent()


def _parse_version(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in v.strip().split("."))
    except Exception:
        return (0,)


def _is_newer(remote: str, local: str) -> bool:
    return _parse_version(remote) > _parse_version(local)


def _latest_known_version(api_url: Optional[str] = None) -> Optional[str]:
    
    import json
    import time

    now = time.time()
    try:
        if _UPDATE_CHECK_FILE.exists():
            cached = json.loads(_UPDATE_CHECK_FILE.read_text())
            if now - cached.get("checked_at", 0) < _UPDATE_CHECK_INTERVAL_SECONDS:
                return cached.get("latest_version") or None
    except Exception:
        pass

    try:
        client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
        latest = client.cli_version().get("version", "")
    except Exception:
        return None

    try:
        _UPDATE_CHECK_FILE.parent.mkdir(parents=True, exist_ok=True)
        _UPDATE_CHECK_FILE.write_text(json.dumps({"checked_at": now, "latest_version": latest}))
    except Exception:
        pass

    return latest or None


@app.callback()
def _main(ctx: typer.Context):
    
    if ctx.invoked_subcommand in (None, "update"):
        return
    latest = _latest_known_version()
    if latest and _is_newer(latest, CLI_VERSION):
        console.print(
            f"[yellow]![/yellow] [dim]Nova versão do Agents CLI disponível: "
            f"{latest} (você está na {CLI_VERSION}). Rode [bold]agents update[/bold] para atualizar.[/dim]\n"
        )


def _collect_artifacts(result: dict) -> list[dict]:
    artifacts = result.get("artifacts", [])
    if not artifacts:
        artifacts = (
            result.get("backend_artifacts", []) +
            result.get("frontend_artifacts", [])
        )
    return artifacts


@app.command()
def generate(
    description: str = typer.Argument(..., help="Describe the project you want to generate"),
    name: str = typer.Option(..., "--name", "-n", help="Project name"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output directory (default: current directory)"),
    language: str = typer.Option("go", "--language", "-l", help="Backend language (go, python)"),
    framework: str = typer.Option("fiber", "--framework", "-f", help="Framework (fiber, gin, echo, fastapi, nextjs, design, frontend, vercel, solid, design_patterns, quality_assessment)"),
    scope: str = typer.Option("backend", "--scope", "-s", help="Scope: backend, frontend, fullstack"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True, help="Override API URL"),
):
    
    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    output_path = agent.resolve_output_path(output or os.getcwd(), name)

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — generating [bold]{name}[/bold]")
    console.print(f"[dim]Output: {output_path}[/dim]\n")
    
    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Generating project...", total=None)

        try:
            result = client.generate(
                objective=description,
                project_name=name,
                language=language,
                framework=framework,
                scope=scope,
            )
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Generation failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Writing files...")
        artifacts = _collect_artifacts(result)

        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = result.get("files", [])

        progress.stop()

    console.print(f"[bold green]✓[/bold green] Project created at [bold]{output_path}[/bold]")
    console.print(f"[dim]{len(written)} files written[/dim]\n")

    if result.get("errors"):
        console.print("[yellow]Warnings:[/yellow]")
        for err in result["errors"]:
            console.print(f"  [dim]• {err}[/dim]")


@app.command("list-skills")
def list_skills(
    agent: Optional[str] = typer.Option(None, "--agent", "-a", help="Filter by agent name"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
):
    
    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()

    try:
        skills = client.list_skills(agent=agent)
    except Exception as e:
        console.print(f"[bold red]✗[/bold red] {e}")
        raise typer.Exit(1)

    table = Table(title="Available Skills", show_lines=False)
    table.add_column("Skill", style="cyan")
    table.add_column("Category", style="dim")
    table.add_column("Description")

    for s in skills:
        table.add_row(s.get("name", ""), s.get("category", ""), s.get("description", ""))

    console.print(table)


@app.command()
def improve(
    instruction: str = typer.Argument(..., help="What to implement or improve in the project"),
    path: Optional[str] = typer.Option(None, "--path", "-p", help="Path to the existing project (default: current directory)"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output directory for generated files (default: project path)"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
):
    
    from app.cli.project_scanner import scan_project

    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    project_path = Path(path or os.getcwd()).resolve()
    output_path = Path(output).resolve() if output else project_path

    if not project_path.is_dir():
        console.print(f"[bold red]✗[/bold red] Path not found: {project_path}")
        raise typer.Exit(1)

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — improving [bold]{project_path.name}[/bold]")
    console.print(f"[dim]Instruction: {instruction}[/dim]\n")

    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Scanning project structure...", total=None)

        project_context = scan_project(str(project_path))
        progress.update(
            task,
            description=f"Scanned {project_context['file_count']} files ({project_context['project_type']}) — sending to agents...",
        )

        try:
            result = client.improve(instruction=instruction, project_context=project_context)
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Improve failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Writing files...")
        artifacts = _collect_artifacts(result)

        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = result.get("files", [])

        progress.stop()

    console.print(f"[bold green]✓[/bold green] Changes written to [bold]{output_path}[/bold]")
    console.print(f"[dim]{len(written)} files written[/dim]\n")

    if result.get("errors"):
        console.print("[yellow]Warnings:[/yellow]")
        for err in result["errors"]:
            console.print(f"  [dim]• {err}[/dim]")


@app.command()
def ask(
    query: str = typer.Argument(..., help="Describe in natural language what you want to do or what problem you have"),
    path: Optional[str] = typer.Option(None, "--path", "-p", help="Path to the project (default: current directory)"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Where to write generated files (default: project path)"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompts and apply everything automatically"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
):
    """
    Ask the AI agent anything in natural language.

    Examples:
      agents ask "criar uma entidade Product no projeto Go"
      agents ask "minha aplicação não está iniciando"
      agents ask "adicionar autenticação NextAuth no meu projeto"
      agents ask "gerar suíte de testes para o módulo payment"
    """
    import json
    import subprocess
    from rich.panel import Panel
    from rich.prompt import Confirm
    from rich.text import Text
    from app.cli.project_scanner import scan_project
    from app.cli.intent_router import detect_user_language

    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    plat_agent = _get_platform_agent()

    # Detect user language from the query for bilingual output
    _ul = detect_user_language(query)
    def _t(pt: str, en: str) -> str:
        return pt if _ul == "pt" else en

    project_path = Path(path or os.getcwd()).resolve()
    output_path = Path(output).resolve() if output else project_path

    if not project_path.is_dir():
        console.print(f"[bold red]✗[/bold red] Path not found: {project_path}")
        raise typer.Exit(1)

    console.print(f"\n[bold cyan]Agents[/bold cyan] — [dim]{project_path.name}[/dim]\n")

    
    try:
        client.health()
    except Exception:
        console.print(f"[bold red]✗[/bold red] {_t('Não foi possível conectar à API. Verifique sua conexão.', 'Could not reach the Agents API. Check your connection.')}")
        raise typer.Exit(1)

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task(_t("Analisando pedido...", "Analyzing request..."), total=None)
        project_context = scan_project(str(project_path))

        
        try:
            intent = client.route_intent(query=query, project_context=project_context)
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Could not analyze request: {e}")
            raise typer.Exit(1)

        progress.stop()

    if intent.get("intent") == "unknown":
        console.print(f"[yellow]![/yellow] {_t('Não foi possível identificar sua solicitação.', 'Could not match your request to any available skill.')}")
        console.print(f"[dim]{_t('Seja mais específico. Ex: criar entidade User ou diagnosticar erro Go', 'Try being more specific. Example: create User entity or diagnose Go error')}[/dim]")
        raise typer.Exit(1)

    
    is_diagnostic = intent.get("is_diagnostic", False)
    agent_name   = intent.get("agent", "")
    skill_name   = intent.get("skill", "")
    params       = intent.get("params", {})
    description  = intent.get("description", skill_name)
    suggestions  = intent.get("suggestions", [])

    plan_text = Text()
    plan_text.append(_t("Entendido: ", "Understood: "), style="bold")
    plan_text.append(f"{description}\n\n", style="white")
    plan_text.append(f"  {_t('Agente', 'Agent' )} : ", style="dim")
    plan_text.append(f"{agent_name}\n", style="cyan")
    plan_text.append(f"  {_t('Skill ', 'Skill' )} : ", style="dim")
    plan_text.append(f"{skill_name}\n", style="cyan")
    if params:
        plan_text.append(f"  {_t('Params', 'Params')} : ", style="dim")
        plan_text.append(f"{json.dumps(params, ensure_ascii=False)}\n", style="dim")
    if is_diagnostic:
        lang = intent.get("detected_language", "go")
        plan_text.append(f"\n  {_t('Ação  ', 'Action')} : ", style="dim")
        plan_text.append(
            _t(
                f"Rodar build, capturar erros e corrigir automaticamente ({lang})",
                f"Run build, capture errors and fix automatically ({lang})",
            ),
            style="yellow",
        )

    title = _t("Plano de Execução", "Execution Plan")
    console.print(Panel(plan_text, title=f"[bold]{title}[/bold]", border_style="cyan", padding=(0, 2)))

    
    proceed = yes or Confirm.ask(f"\n{_t('Executar?', 'Proceed?')}", default=False)
    if not proceed:
        console.print(f"[dim]{_t('Operação cancelada.', 'Operation cancelled.')}[/dim]")
        raise typer.Exit(0)

    console.print()

    
    if is_diagnostic:
        lang = intent.get("detected_language", "go")

        
        verify_cmds: dict[str, list[str]] = {
            "go":     ["go", "build", "./..."],
            "nextjs": ["npx", "tsc", "--noEmit"],
            "python": ["python", "-m", "py_compile"],
        }
        
        all_files = project_context.get("files", [])
        has_compose = any(
            f.get("path", "") in ("docker-compose.yml", "docker-compose.yaml")
            for f in all_files
        )
        verify_cmd = verify_cmds.get(lang, [])

        def _run_build(cmd: list[str]) -> tuple[bool, str]:
            """Run a build command; return (passed, output)."""
            if not cmd:
                return True, ""
            try:
                proc = subprocess.run(
                    cmd, cwd=str(project_path),
                    capture_output=True, text=True, timeout=120,
                )
                out = (proc.stderr + proc.stdout).strip()
                return proc.returncode == 0, out
            except Exception as exc:
                return False, str(exc)

        def _run_docker_build() -> tuple[bool, str]:
            try:
                proc = subprocess.run(
                    ["docker", "compose", "build"],
                    cwd=str(project_path),
                    capture_output=True, text=True, timeout=300,
                )
                out = (proc.stderr + proc.stdout).strip()
                return proc.returncode == 0, out
            except Exception as exc:
                return False, str(exc)

        def _collect_source_files(error_out: str) -> list[dict[str, str]]:
            priority_names = {"go.mod", "go.sum", "Dockerfile", "docker-compose.yml", "docker-compose.yaml"}
            priority = [f for f in all_files if f.get("path", "") in priority_names]
            
            cmd_go = [
                f for f in all_files
                if f.get("path", "").startswith("cmd/") and f.get("path", "").endswith(".go")
                and f not in priority
            ]
            matched = [
                f for f in all_files
                if f.get("path", "") in error_out and f not in priority and f not in cmd_go
            ]
            combined = priority + cmd_go + matched
            return [
                {"path": f["path"], "content": f.get("content") or ""}
                for f in (combined or all_files[:20])
            ]

        module_name = ""
        for f in all_files:
            if f.get("path") == "go.mod":
                for line in (f.get("content") or "").splitlines():
                    if line.startswith("module "):
                        module_name = line.split()[1]
                        break

        
        with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as p:
            cmd_str = " ".join(verify_cmd)
            p.add_task(_t(f"Rodando `{cmd_str}`...", f"Running `{cmd_str}`..."), total=None)
            passed, error_output = _run_build(verify_cmd)
            p.stop()

        
        if passed and has_compose:
            with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as p:
                p.add_task(_t("Rodando docker compose build...", "Running docker compose build..."), total=None)
                passed, error_output = _run_docker_build()
                p.stop()

        
        if passed:
            console.print(f"[dim]{_t('Build passou — analisando a descrição do erro...', 'Build passed — analyzing described error...')}[/dim]")
            error_output = query

        
        MAX_RETRIES = 3
        result: dict[str, Any] = {}
        all_written: list[str] = []

        for attempt in range(1, MAX_RETRIES + 1):
            if not error_output:
                break

            if error_output != query:
                console.print(f"[yellow]{_t(f'Iteração {attempt} — {len(error_output.splitlines())} linha(s) de erro capturada(s)', f'Iteration {attempt} — {len(error_output.splitlines())} error line(s) captured')}[/yellow]")
            else:
                console.print(f"[yellow]{_t('Analisando erro descrito pelo usuário...', 'Analyzing described error...')}[/yellow]")

            with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as p:
                p.add_task(_t("Diagnóstico em andamento...", "Running diagnostic..."), total=None)
                try:
                    result = client.diagnose(
                        language=lang,
                        error_output=error_output,
                        source_files=_collect_source_files(error_output),
                        module_name=module_name,
                    )
                except Exception as e:
                    p.stop()
                    console.print(f"[bold red]✗[/bold red] {_t('Diagnóstico falhou', 'Diagnostic failed')}: {e}")
                    raise typer.Exit(1)
                p.stop()

            artifacts_this = result.get("artifacts", [])
            if artifacts_this:
                written = plat_agent.write_artifacts(artifacts_this, output_path)
                all_written.extend(written)
                console.print(f"[bold green]✓[/bold green] {result.get('summary', _t('Corrigido', 'Fixed'))}")
                for fw in written:
                    if not fw.endswith("diagnostic_report.md"):
                        console.print(f"  [green]•[/green] {fw}")

            
            if attempt < MAX_RETRIES:
                with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as p:
                    p.add_task(_t("Verificando se o fix funcionou...", "Verifying fix..."), total=None)
                    
                    project_context = scan_project(str(project_path))
                    all_files = project_context.get("files", [])
                    v_passed, v_out = _run_build(verify_cmd)
                    p.stop()

                
                if v_passed and has_compose:
                    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as p:
                        p.add_task(_t("Verificando docker compose build...", "Verifying docker compose build..."), total=None)
                        v_passed, v_out = _run_docker_build()
                        p.stop()

                if v_passed:
                    console.print(f"\n[bold green]✓[/bold green] {_t('Verificação passou — projeto compila corretamente!', 'Verification passed — project builds successfully!')}")
                    error_output = ""
                    break
                else:
                    console.print(f"[yellow]{_t('Novo erro detectado — aplicando fix adicional...', 'New error detected — applying additional fix...')}[/yellow]")
                    error_output = v_out

        artifacts = result.get("artifacts", [])
    else:
        
        with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as p:
            t = p.add_task(_t("Gerando código...", "Generating code..."), total=None)
            try:
                result = client.execute_skill(agent=agent_name, skill=skill_name, params=params)
            except Exception as e:
                p.stop()
                console.print(f"[bold red]✗[/bold red] {_t('Execução falhou', 'Execution failed')}: {e}")
                raise typer.Exit(1)
            p.stop()

        artifacts = _collect_artifacts(result)
        all_written: list[str] = []

    
    written: list[str] = []
    if artifacts and not is_diagnostic:
        written = plat_agent.write_artifacts(artifacts, output_path)
        all_written = written

    if is_diagnostic:
        total = len([w for w in all_written if not w.endswith("diagnostic_report.md")])
        if total:
            console.print(f"\n[dim]{_t(f'{total} arquivo(s) corrigido(s) em', f'{total} file(s) fixed in')} {output_path}[/dim]")
    elif result.get("success", True) and written:
        console.print(f"[bold green]✓[/bold green] {result.get('summary', _t('Concluído', 'Done'))}")
        console.print(f"[dim]{len(written)} {_t('arquivo(s) escritos em', 'file(s) written to')} {output_path}[/dim]\n")
        for f in written:
            console.print(f"  [green]•[/green] {f}")
    elif not written:
        console.print(f"[bold green]✓[/bold green] {result.get('summary', _t('Concluído', 'Done'))}")
    else:
        console.print(f"[bold red]✗[/bold red] {result.get('error', _t('Falha na execução', 'Execution failed'))}")

    

    if not suggestions:
        console.print()
        return

    console.print(f"\n[bold]{_t('Próximos passos sugeridos:', 'Suggested next steps:')}[/bold]")
    for i, s in enumerate(suggestions, 1):
        sug_type = s.get("type", "skill")
        if sug_type == "command":
            console.print(f"  [dim]{i}.[/dim] {s['description']}  [dim]→  {s.get('command', '')}[/dim]")
        else:
            console.print(f"  [dim]{i}.[/dim] {s['description']}")

    console.print()

    for suggestion in suggestions:
        sug_type   = suggestion.get("type", "skill")
        sug_desc   = suggestion.get("description", "")

        
        if sug_type == "command":
            sug_cmd = suggestion.get("command", "")
            if not sug_cmd:
                continue
            run = yes or Confirm.ask(f"{_t('Executar', 'Run')}: [cyan]{sug_cmd}[/cyan]?", default=False)
            if not run:
                continue
            with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as p:
                t = p.add_task(f"Rodando `{sug_cmd}`...", total=None)
                try:
                    proc = subprocess.run(
                        sug_cmd, shell=True, cwd=str(project_path),
                        capture_output=True, text=True, timeout=120,
                    )
                    output_text = (proc.stdout + proc.stderr).strip()
                    p.stop()
                    if proc.returncode == 0:
                        console.print(f"  [green]✓[/green] {sug_desc}")
                        if output_text:
                            console.print(f"  [dim]{output_text[:200]}[/dim]")
                    else:
                        console.print(f"  [yellow]![/yellow] {sug_desc} — saiu com código {proc.returncode}")
                        if output_text:
                            console.print(f"  [dim]{output_text[:300]}[/dim]")
                except Exception as exc:
                    p.stop()
                    console.print(f"  [red]✗[/red] {sug_cmd}: {exc}")
            continue

        
        sug_agent  = suggestion.get("agent", "")
        sug_skill  = suggestion.get("skill", "")
        sug_params = dict(suggestion.get("params", {}))

        
        for k, v in params.items():
            if k not in sug_params:
                sug_params[k] = v

        apply = yes or Confirm.ask(f"{_t('Aplicar', 'Apply')}: [cyan]{sug_desc}[/cyan]?", default=False)
        if not apply:
            continue

        with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as p:
            t = p.add_task(f"Executando {sug_skill}...", total=None)
            try:
                sug_result = client.execute_skill(agent=sug_agent, skill=sug_skill, params=sug_params)
            except Exception as e:
                p.stop()
                console.print(f"  [red]✗[/red] {sug_skill}: {e}")
                continue
            p.stop()

        sug_artifacts = _collect_artifacts(sug_result)
        if sug_artifacts:
            sug_written = plat_agent.write_artifacts(sug_artifacts, output_path)
            console.print(f"  [green]✓[/green] {sug_desc} — {len(sug_written)} arquivo(s)")
        else:
            console.print(f"  [green]✓[/green] {sug_desc}")

    console.print()


@app.command()
def diagnose(
    path: Optional[str] = typer.Option(None, "--path", "-p", help="Path to the project with errors (default: current directory)"),
    language: Optional[str] = typer.Option(None, "--language", "-l", help="Language: go, nextjs, python (auto-detected if omitted)"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Directory to write fixed files (default: project path)"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
):
    """Diagnose and fix build/compile/runtime errors in Go, Next.js, or Python projects."""
    import json
    import subprocess
    from app.cli.project_scanner import scan_project

    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    project_path = Path(path or os.getcwd()).resolve()
    output_path = Path(output).resolve() if output else project_path

    if not project_path.is_dir():
        console.print(f"[bold red]✗[/bold red] Path not found: {project_path}")
        raise typer.Exit(1)

    
    detected_lang = language
    if not detected_lang:
        if (project_path / "go.mod").exists():
            detected_lang = "go"
        elif (project_path / "package.json").exists() and (project_path / "next.config.js").exists() or (project_path / "next.config.ts").exists():
            detected_lang = "nextjs"
        elif list(project_path.glob("*.py")) or (project_path / "requirements.txt").exists():
            detected_lang = "python"

    if not detected_lang:
        console.print("[bold red]✗[/bold red] Could not detect project language. Use --language go|nextjs|python")
        raise typer.Exit(1)

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — diagnosing [bold]{project_path.name}[/bold] ([dim]{detected_lang}[/dim])")

    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        
        task = progress.add_task("Running build to capture errors...", total=None)
        error_output = ""

        build_commands = {
            "go":     ["go", "build", "./..."],
            "nextjs": ["npx", "tsc", "--noEmit"],
            "python": ["python", "-m", "py_compile"],
        }
        cmd = build_commands.get(detected_lang, [])

        if cmd:
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(project_path),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                error_output = (proc.stderr + proc.stdout).strip()
            except FileNotFoundError:
                error_output = f"Build tool not found: {cmd[0]}"
            except subprocess.TimeoutExpired:
                error_output = "Build command timed out after 60s"

        if not error_output:
            progress.stop()
            console.print("[bold green]✓[/bold green] No errors detected — build passed.")
            raise typer.Exit(0)

        progress.update(task, description="Scanning project files...")
        project_context = scan_project(str(project_path))

        
        all_files = project_context.get("files", [])
        error_files = [
            f for f in all_files
            if f.get("path", "") in error_output or error_output.count(f.get("path", "xx")) > 0
        ]
        
        source_files = error_files if error_files else all_files[:20]

        
        api_files = [
            {"path": f["path"], "content": f.get("content") or ""}
            for f in source_files
            if f.get("path")
        ]

        module_name = ""
        if detected_lang == "go":
            gomod = project_path / "go.mod"
            if gomod.exists():
                for line in gomod.read_text().splitlines():
                    if line.startswith("module "):
                        module_name = line.split()[1]
                        break

        progress.update(task, description=f"Sending {len(api_files)} file(s) to diagnostic agent...")

        try:
            result = client.diagnose(
                language=detected_lang,
                error_output=error_output,
                source_files=api_files,
                module_name=module_name,
            )
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Diagnostic failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Applying fixes...")
        artifacts = result.get("artifacts", [])

        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = []

        progress.stop()

    if result.get("success"):
        console.print(f"[bold green]✓[/bold green] {result.get('summary', 'Diagnosis complete')}")
        if written:
            console.print(f"[dim]{len(written)} file(s) fixed and written to {output_path}[/dim]\n")
            for f in written:
                console.print(f"  [green]•[/green] {f}")
        else:
            console.print("[dim]Review the diagnostic_report.md for analysis and suggested fixes.[/dim]")
    else:
        console.print(f"[bold red]✗[/bold red] {result.get('error', 'Diagnostic could not determine fixes')}")

    if result.get("instructions"):
        console.print("\n[bold]Next steps:[/bold]")
        for step in result["instructions"]:
            console.print(f"  [dim]• {step}[/dim]")


@app.command()
def update(
    force: bool = typer.Option(False, "--force", "-f", help="Reinstall even if already on the latest version"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
):
    """Download and install the latest Agents CLI binary, replacing the one currently running."""
    import shutil as _shutil
    import stat
    import subprocess
    import tempfile

    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — current version [bold]{CLI_VERSION}[/bold]")

    try:
        latest = client.cli_version().get("version", "")
    except Exception as e:
        console.print(f"[bold red]✗[/bold red] Could not check the latest version: {e}")
        raise typer.Exit(1)

    if not latest:
        console.print("[bold red]✗[/bold red] Server did not return a version.")
        raise typer.Exit(1)

    if not force and not _is_newer(latest, CLI_VERSION):
        console.print(f"[bold green]✓[/bold green] Already up to date (v{CLI_VERSION}).")
        return

    system = platform.system()
    if system == "Windows":
        is_windows = True
        target_os = "windows"
    elif system == "Linux":
        is_windows = False
        target_os = "linux"
    elif system == "Darwin":
        is_windows = False
        target_os = "macos"
    else:
        console.print(
            f"[bold red]✗[/bold red] Self-update is not supported on {system} yet. "
            "Please reinstall using a supported release artifact."
        )
        raise typer.Exit(1)

    raw_exe = sys.executable if getattr(sys, "frozen", False) else (_shutil.which("agents") or "")
    current_exe = Path(raw_exe) if raw_exe else None
    if not current_exe or not current_exe.exists() or "python" in current_exe.name.lower():
        console.print(
            "[yellow]![/yellow] `agents update` only works for the installed binary "
            "(not when running from source, e.g. via `python -m`).\n"
            f"[dim]Reinstall manually: curl -fsSL {client._base}/cli/install.sh | bash[/dim]"
        )
        raise typer.Exit(1)

    console.print(f"[dim]New version available: {latest}[/dim]")

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task(f"Downloading v{latest}...", total=None)

        try:
            tmp_fd, tmp_name = tempfile.mkstemp(dir=str(current_exe.parent), prefix=".agents-update-")
        except PermissionError:
            # Common system installs (e.g. /usr/local/bin) aren't writable by a
            # regular user — fall back to the system temp dir. The install step
            # below already handles the privileged move via sudo.
            tmp_fd, tmp_name = tempfile.mkstemp(prefix=".agents-update-")
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)

        try:
            client.download_cli_binary(tmp_path, target_os=target_os)
        except Exception as e:
            progress.stop()
            tmp_path.unlink(missing_ok=True)
            console.print(f"[bold red]✗[/bold red] Download failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Installing...")

        if not is_windows:
            tmp_path.chmod(tmp_path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
            try:
                os.replace(tmp_path, current_exe)
            except OSError:
                
                
                progress.stop()
                console.print(f"[yellow]![/yellow] Could not replace {current_exe} directly — retrying with sudo...")
                rc = subprocess.run(["sudo", "mv", str(tmp_path), str(current_exe)]).returncode
                if rc != 0:
                    console.print("[bold red]✗[/bold red] Update failed.")
                    raise typer.Exit(1)
        else:
            
            staged = current_exe.with_name(current_exe.stem + ".new.exe")
            tmp_path.replace(staged)
            subprocess.Popen(
                ["cmd", "/c", "timeout", "/t", "2", "&&", "move", "/Y", str(staged), str(current_exe)],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0),
            )

        progress.stop()

    if is_windows:
        console.print(f"[bold green]✓[/bold green] v{latest} staged — finishing install in a few seconds. Re-open your terminal.")
    else:
        console.print(f"[bold green]✓[/bold green] Updated to v{latest}.")


@app.command()
def architect(
    objective: str = typer.Argument(..., help="Business objective or product description"),
    name: str = typer.Option(..., "--name", "-n", help="Project/session name"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output directory (default: current directory)"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
):
    """Design system architecture from business objectives (patterns, diagrams, decisions)."""
    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    output_path = agent.resolve_output_path(output or os.getcwd(), name)

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — architecting [bold]{name}[/bold]")
    console.print(f"[dim]Objective: {objective}[/dim]\n")

    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Designing architecture...", total=None)

        try:
            result = client.route_intent(
                query=f"Arquitetar: {objective}",
                project_context={"files": [], "project_type": "greenfield"},
            )
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Architecture design failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Writing architecture artifacts...")
        artifacts = _collect_artifacts(result)

        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = result.get("files", [])

        progress.stop()

    console.print(f"[bold green]✓[/bold green] Architecture created at [bold]{output_path}[/bold]")
    console.print(f"[dim]{len(written)} files written[/dim]\n")

    if result.get("errors"):
        console.print("[yellow]Warnings:[/yellow]")
        for err in result["errors"]:
            console.print(f"  [dim]• {err}[/dim]")


@app.command()
def quality(
    path: str = typer.Argument(".", help="Path to project to assess"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output directory for report"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
):
    """Assess architecture quality (maintainability, extensibility, testability, scalability, security)."""
    from app.cli.project_scanner import scan_project

    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    project_path = Path(path).resolve()
    output_path = Path(output).resolve() if output else project_path

    if not project_path.is_dir():
        console.print(f"[bold red]✗[/bold red] Path not found: {project_path}")
        raise typer.Exit(1)

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — quality assessment for [bold]{project_path.name}[/bold]\n")

    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Scanning project...", total=None)
        project_context = scan_project(str(project_path))
        progress.update(task, description=f"Assessing quality ({project_context['file_count']} files)...")

        try:
            result = client.execute_skill(
                agent="quality_assessment",
                skill="quality_assessment.generate_quality_report",
                params={"project_context": project_context},
            )
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Quality assessment failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Writing report...")
        artifacts = _collect_artifacts(result)

        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = []

        progress.stop()

    console.print(f"[bold green]✓[/bold green] Quality report written to [bold]{output_path}[/bold]")
    console.print(f"[dim]{len(written)} files[/dim]\n")


@app.command()
def solid(
    path: str = typer.Argument(".", help="Path to project to analyze"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output directory for report"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
):
    """Analyze codebase for SOLID principle violations."""
    from app.cli.project_scanner import scan_project

    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    project_path = Path(path).resolve()
    output_path = Path(output).resolve() if output else project_path

    if not project_path.is_dir():
        console.print(f"[bold red]✗[/bold red] Path not found: {project_path}")
        raise typer.Exit(1)

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — SOLID analysis for [bold]{project_path.name}[/bold]\n")

    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Scanning project...", total=None)
        project_context = scan_project(str(project_path))
        progress.update(task, description=f"Analyzing SOLID principles ({project_context['file_count']} files)...")

        try:
            result = client.execute_skill(
                agent="solid",
                skill="solid.analyze_solid_principles",
                params={"design_input": project_context},
            )
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] SOLID analysis failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Writing report...")
        artifacts = _collect_artifacts(result)

        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = []

        progress.stop()

    console.print(f"[bold green]✓[/bold green] SOLID report written to [bold]{output_path}[/bold]")
    console.print(f"[dim]{len(written)} files[/dim]\n")


@app.command()
def patterns(
    context: str = typer.Argument(..., help="Domain context (e.g. 'Order management', 'Payment processing')"),
    pattern: Optional[str] = typer.Option(None, "--pattern", "-p", help="Specific pattern (factory, strategy, cqrs, etc.)"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output directory"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
):
    """Generate design pattern implementations for a domain context."""
    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    output_path = agent.resolve_output_path(output or os.getcwd(), "design-patterns")

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — design patterns for [bold]{context}[/bold]\n")

    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Generating patterns...", total=None)

        try:
            result = client.execute_skill(
                agent="design_patterns",
                skill="design_patterns.recommend_patterns",
                params={"context": context, "pattern": pattern} if pattern else {"context": context},
            )
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Pattern generation failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Writing files...")
        artifacts = _collect_artifacts(result)

        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = []

        progress.stop()

    console.print(f"[bold green]✓[/bold green] Patterns written to [bold]{output_path}[/bold]")
    console.print(f"[dim]{len(written)} files[/dim]\n")


@app.command()
def nextjs(
    command: str = typer.Argument(..., help="Subcommand: component, page, layout, action, auth, middleware, form, api, streaming, isr, crud, metadata, og, sitemap, optimize"),
    name: str = typer.Option(..., "--name", "-n", help="Name (component, page route, action name, etc.)"),
    description: Optional[str] = typer.Option(None, "--description", "-d", help="Description"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output directory"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
    **kwargs,
):
    """Generate Next.js 15 App Router code (components, pages, actions, auth, etc.)."""
    import json

    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    output_path = agent.resolve_output_path(output or os.getcwd(), "nextjs-app")

    skill_map = {
        "component": "nextjs.generate_component",
        "page": "nextjs.generate_page",
        "layout": "nextjs.generate_layout",
        "loading": "nextjs.generate_loading",
        "error": "nextjs.generate_error_page",
        "form": "nextjs.generate_form_component",
        "action": "nextjs.generate_server_action",
        "api": "nextjs.generate_api_route",
        "middleware": "nextjs.generate_middleware",
        "auth": "nextjs.setup_nextauth",
        "protected": "nextjs.generate_protected_route",
        "streaming": "nextjs.generate_streaming_page",
        "isr": "nextjs.implement_isr",
        "crud": "nextjs.generate_crud_actions",
        "metadata": "nextjs.generate_metadata",
        "og": "nextjs.generate_og_image",
        "sitemap": "nextjs.generate_sitemap",
        "optimize": "nextjs.optimize_images",
        "fonts": "nextjs.optimize_fonts",
        "codesplit": "nextjs.implement_code_splitting",
        "decompose": "nextjs.decompose_into_components",
        "routing": "nextjs.generate_route_structure",
    }

    skill = skill_map.get(command)
    if not skill:
        console.print(f"[bold red]✗[/bold red] Unknown subcommand: {command}")
        console.print(f"Available: {', '.join(skill_map.keys())}")
        raise typer.Exit(1)

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — Next.js [bold]{command}[/bold]\n")

    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    params = {"name": name}
    if description:
        params["description"] = description

    
    for k, v in kwargs.items():
        if v is not None:
            params[k] = v

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task(f"Generating Next.js {command}...", total=None)

        try:
            result = client.execute_skill(agent="nextjs", skill=skill, params=params)
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Generation failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Writing files...")
        artifacts = _collect_artifacts(result)

        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = []

        progress.stop()

    console.print(f"[bold green]✓[/bold green] Next.js {command} written to [bold]{output_path}[/bold]")
    console.print(f"[dim]{len(written)} files[/dim]\n")


@app.command()
def design(
    command: str = typer.Argument(..., help="Subcommand: tokens, theme, palette, system, dashboard, table, sidebar, layout, accessibility, animations, variants, shadcn, skip-links, loading"),
    name: str = typer.Option(..., "--name", "-n", help="Name (component, palette name, etc.)"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output directory"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
    **kwargs,
):
    """Generate design system components (tokens, themes, dashboards, tables, accessibility, animations)."""
    import json

    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    output_path = agent.resolve_output_path(output or os.getcwd(), "design-system")

    skill_map = {
        "tokens": "design.generate_design_tokens_css",
        "theme": "design.generate_tailwind_config",
        "palette": "design.generate_color_palette",
        "system": "design.generate_design_system",
        "dashboard": "design.generate_dashboard",
        "table": "design.generate_data_table",
        "sidebar": "design.generate_sidebar_layout",
        "layout": "design.generate_responsive_layout",
        "accessibility": "design.audit_accessibility",
        "animations": "design.implement_animations",
        "variants": "design.generate_component_variants",
        "shadcn": "design.setup_shadcn",
        "skip-links": "design.generate_skip_links",
        "loading": "design.generate_loading_ui",
        "dark-mode": "design.implement_dark_mode",
        "type-scale": "design.generate_type_scale",
        "fonts": "design.setup_next_fonts",
    }

    skill = skill_map.get(command)
    if not skill:
        console.print(f"[bold red]✗[/bold red] Unknown subcommand: {command}")
        console.print(f"Available: {', '.join(skill_map.keys())}")
        raise typer.Exit(1)

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — Design [bold]{command}[/bold]\n")

    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    params = {"name": name}
    for k, v in kwargs.items():
        if v is not None:
            params[k] = v

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task(f"Generating design {command}...", total=None)

        try:
            result = client.execute_skill(agent="design", skill=skill, params=params)
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Generation failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Writing files...")
        artifacts = _collect_artifacts(result)

        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = []

        progress.stop()

    console.print(f"[bold green]✓[/bold green] Design {command} written to [bold]{output_path}[/bold]")
    console.print(f"[dim]{len(written)} files[/dim]\n")


@app.command()
def vercel(
    command: str = typer.Argument(..., help="Subcommand: deploy, edge-config, kv, cron, logs"),
    project: str = typer.Option(..., "--project", "-p", help="Project name"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output directory"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
    **kwargs,
):
    """Vercel deployment and platform utilities."""
    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    output_path = agent.resolve_output_path(output or os.getcwd(), "vercel")

    skill_map = {
        "deploy": "vercel.generate_deploy_config",
        "edge-config": "vercel.generate_edge_config",
        "kv": "vercel.generate_kv_usage",
        "cron": "vercel.generate_cron_jobs",
        "logs": "vercel.generate_log_drain",
    }

    skill = skill_map.get(command)
    if not skill:
        console.print(f"[bold red]✗[/bold red] Unknown subcommand: {command}")
        console.print(f"Available: {', '.join(skill_map.keys())}")
        raise typer.Exit(1)

    console.print(f"\n[bold cyan]Agents CLI[/bold cyan] — Vercel [bold]{command}[/bold]\n")

    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    params = {"project": project}
    for k, v in kwargs.items():
        if v is not None:
            params[k] = v

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task(f"Generating Vercel {command}...", total=None)

        try:
            result = client.execute_skill(agent="vercel", skill=skill, params=params)
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Generation failed: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Writing files...")
        artifacts = _collect_artifacts(result)

        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = []

        progress.stop()

    console.print(f"[bold green]✓[/bold green] Vercel {command} written to [bold]{output_path}[/bold]")
    console.print(f"[dim]{len(written)} files[/dim]\n")


@app.command()
def grok(
    instruction: str = typer.Argument(..., help="Descreva o que avaliar/melhora no projeto (PT/EN)"),
    path: Optional[str] = typer.Option(None, "--path", "-p", help="Caminho do projeto (default: diretório atual)"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Onde escrever arquivos gerados (default: project path)"),
    evaluate_only: bool = typer.Option(False, "--evaluate", "-e", help="Apenas avaliar (não executar skills)"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Aplicar sem confirmação"),
    api_url: Optional[str] = typer.Option(None, "--api-url", hidden=True),
):
    """
    Grok-powered project evaluator + improver — avalia projeto existente e aplica melhorias com skills.

    Usa Grok (xAI) forçado via GROCK_API_TOKEN + Skills para entender requisitos e gerar/corrigir código.

    Exemplos:
      agents grok "analisar e adicionar autenticação JWT com refresh token" --path ./my-api
      agents grok "avaliar qualidade e otimizar performance do dashboard" --path ./next-app --evaluate
      agents grok "corrigir build Go e adicionar testes para payment gateway" --path ./go-service --yes
    """
    from app.cli.project_scanner import scan_project
    from rich.panel import Panel

    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()
    agent = _get_platform_agent()

    project_path = Path(path or os.getcwd()).resolve()
    output_path = Path(output).resolve() if output else project_path

    if not project_path.is_dir():
        console.print(f"[bold red]✗[/bold red] Path not found: {project_path}")
        raise typer.Exit(1)

    console.print(f"\n[bold cyan]Grok + Skills[/bold cyan] — [dim]{project_path.name}[/dim]")
    console.print(f"[dim]Instrução: {instruction}[/dim]")
    if evaluate_only:
        console.print("[dim]Modo: apenas avaliação (sem escrita)[/dim]")
    console.print()

    try:
        client.health()
    except Exception:
        console.print("[bold red]✗[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    # Mostra status Grok
    try:
        grok_info = client.grok_status()
        provider = grok_info.get("provider_label", grok_info.get("model", "unknown"))
        grok_forced = grok_info.get("grok_forced", False)
        status_str = f"Grok forçado: {grok_forced} — provider: {provider}"
        console.print(f"[dim]{status_str}[/dim]\n")
    except Exception:
        pass

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Escaneando projeto...", total=None)
        project_context = scan_project(str(project_path))
        progress.update(task, description=f"Escaneados {project_context['file_count']} arquivos ({project_context['project_type']}) — Grok avaliando...")
        try:
            if evaluate_only:
                result = client.grok_evaluate(instruction=instruction, project_context=project_context)
            else:
                # Primeiro avalia
                result = client.grok_evaluate(instruction=instruction, project_context=project_context)
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Grok evaluate falhou: {e}")
            raise typer.Exit(1)
        progress.stop()

    # Mostra análise
    analysis = result.get("analysis", "")
    skills = result.get("skills", result.get("suggested_skills", []))
    if analysis:
        console.print(Panel(analysis[:2000], title="[bold]Grok Análise[/bold]", border_style="magenta", padding=(0, 2)))
    if skills:
        table = Table(title="Skills Sugeridas por Grok", show_lines=False)
        table.add_column("#", style="dim", width=3)
        table.add_column("Agent", style="cyan")
        table.add_column("Skill", style="yellow")
        table.add_column("Reason", style="white")
        for i, s in enumerate(skills[:10], 1):
            table.add_row(str(i), s.get("agent", ""), s.get("skill", ""), s.get("reason", s.get("description", ""))[:80])
        console.print(table)
    else:
        console.print("[yellow]Nenhuma skill mapeada — Grok não conseguiu mapear requisitos. Tente ser mais específico.[/yellow]")

    if evaluate_only:
        console.print("\n[dim]Avaliação concluída (--evaluate). Nenhum arquivo foi escrito.[/dim]\n")
        return

    if not skills:
        raise typer.Exit(0)

    
    from rich.prompt import Confirm
    if not yes:
        proceed = Confirm.ask("\n[yellow]Aplicar essas mudanças?[/yellow]", default=False)
        if not proceed:
            console.print("[dim]Operação cancelada.[/dim]")
            raise typer.Exit(0)

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Aplicando melhorias com Grok + Skills...", total=None)
        try:
            exec_result = client.grok_improve(instruction=instruction, project_context=project_context, execute=True)
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]✗[/bold red] Grok improve falhou: {e}")
            raise typer.Exit(1)
        progress.update(task, description="Escrevendo arquivos...")
        artifacts = exec_result.get("artifacts", [])
        if artifacts:
            written = agent.write_artifacts(artifacts, output_path)
        else:
            written = []
        progress.stop()

    console.print(f"\n[bold green]✓[/bold green] {exec_result.get('summary', 'Melhorias aplicadas')}")
    if written:
        console.print(f"[dim]{len(written)} arquivo(s) escritos em {output_path}[/dim]")
        for f in written:
            console.print(f"  [green]•[/green] {f}")
    if exec_result.get("errors"):
        console.print("\n[yellow]Avisos:[/yellow]")
        for err in exec_result["errors"]:
            console.print(f"  [dim]• {err}[/dim]")
    console.print()



@app.command()
def plan(
    instruction: str = typer.Argument(..., help="Describe what to plan/implement (EN)"),
    path: str | None = typer.Option(None, "--path", "-p", help="Project path (default: current dir)"),
    project_type: str = typer.Option("auto", "--type", "-t", help="Project type: go | nextjs | python | node | auto"),
    max_steps: int = typer.Option(8, "--max-steps", help="Max steps in plan"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Approve and execute automatically"),
    api_url: str | None = typer.Option(None, "--api-url", hidden=True),
):
    """
    Plan and execute complex tasks using Grok + Skills (Plan-First).

    MCP analyzes the project, Grok creates an ordered execution plan,
    shows it for approval, and executes step by step.

    Examples:
      agents plan "read kanban.txt and improve card descriptions" --path ./project
      agents plan "create REST API for orders with JWT auth" --path ./api --type go
      agents plan "refactor React component to Server Components" --path ./web --type nextjs
      agents plan "generate full technical spec for project" --path . --yes
    """
    from app.cli.project_scanner import scan_project
    from rich.panel import Panel
    from rich.prompt import Confirm

    client = AgentsClient(base_url=api_url) if api_url else AgentsClient()

    project_path = Path(path or os.getcwd()).resolve()
    if not project_path.is_dir():
        console.print(f"[bold red]Error[/bold red] Path not found: {project_path}")
        raise typer.Exit(1)

    console.print(f"\n[bold cyan]Plan-First (Grok + Skills)[/bold cyan] — [dim]{project_path.name}[/dim]")
    console.print(f"[dim]Instruction: {instruction}[/dim]")
    console.print()

    try:
        client.health()
    except Exception:
        console.print("[bold red]Error[/bold red] Could not reach the Agents API. Check your connection.")
        raise typer.Exit(1)

    try:
        grok_info = client.grok_status()
        provider = grok_info.get("provider_label", grok_info.get("model", "unknown"))
        grok_forced = grok_info.get("grok_forced", False)
        console.print(f"[dim]Grok forced: {grok_forced} — provider: {provider}[/dim]\n")
    except Exception:
        pass

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Scanning project...", total=None)
        project_context = scan_project(str(project_path))
        progress.update(task, description=f"Scanned {project_context['file_count']} files ({project_context['project_type']}) — Creating plan with Grok...")

        try:
            plan_result = client.create_execution_plan(
                instruction=instruction,
                project_path=str(project_path),
                project_type=project_type,
                max_steps=max_steps,
            )
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]Error[/bold red] Failed to create plan: {e}")
            raise typer.Exit(1)
        progress.stop()

    if "error" in plan_result:
        console.print(f"[bold red]Error[/bold red] {plan_result['error']}")
        raise typer.Exit(1)

    plan_id = plan_result.get("plan_id")
    analysis = plan_result.get("analysis", "")
    steps = plan_result.get("steps", [])

    if analysis:
        console.print(Panel(analysis[:2000], title="[bold]Grok Analysis[/bold]", border_style="magenta", padding=(0, 2)))

    if steps:
        table = Table(title=f"Execution Plan ({len(steps)} steps)", show_lines=False)
        table.add_column("#", style="dim", width=3)
        table.add_column("Skill", style="cyan")
        table.add_column("Params", style="yellow")
        table.add_column("Reason", style="white")
        table.add_column("Depends On", style="dim", width=10)
        table.add_column("Conf", style="green", width=6)
        for step in steps:
            params_str = str(step.get("params", {}))[:60]
            deps = ", ".join(map(str, step.get("depends_on", []))) or "-"
            conf = f"{step.get('confidence', 0):.0%}"
            table.add_row(str(step.get("step", "")), step.get("skill", ""), params_str, step.get("reason", "")[:60], deps, conf)
        console.print(table)
    else:
        console.print("[yellow]No steps generated in plan.[/yellow]")
        raise typer.Exit(0)

    if not yes:
        proceed = Confirm.ask("\n[yellow]Approve and execute this plan?[/yellow]", default=True)
        if not proceed:
            console.print("[dim]Operation cancelled.[/dim]")
            raise typer.Exit(0)

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Executing plan...", total=None)

        try:
            approve_result = client.approve_plan(plan_id=plan_id, approved=True)
            if "error" in approve_result:
                raise Exception(approve_result["error"])
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]Error[/bold red] Failed to approve plan: {e}")
            raise typer.Exit(1)

        progress.update(task, description="Executing steps...")

        try:
            exec_result = client.execute_plan(plan_id=plan_id)
        except Exception as e:
            progress.stop()
            console.print(f"[bold red]Error[/bold red] Execution failed: {e}")
            raise typer.Exit(1)

        progress.stop()

    exec_status = exec_result.get("status", "unknown")
    results = exec_result.get("results", [])
    completed = exec_result.get("completed_steps", 0)
    total = exec_result.get("total_steps", len(results))

    status_color = "green" if exec_status == "completed" else "red"
    console.print(f"\n[bold {status_color}]\u25cf[/] Status: {exec_status.upper()} ({completed}/{total} steps)")

    for r in results:
        status_icon = "\u2713" if r.get("success") else "\u2717"
        color = "green" if r.get("success") else "red"
        step = r.get("step", "")
        skill = r.get("skill", "")
        summary = r.get("summary", r.get("error", ""))[:80]
        console.print(f"  [{color}]{status_icon}[/{color}] Step {step}: {skill} — {summary}")

    if exec_result.get("artifacts"):
        console.print(f"\n[dim]{len(exec_result['artifacts'])} artifacts generated[/dim]")

    console.print()


@app.command()
def version():
    """Show CLI version and API status."""
    client = AgentsClient()
    console.print(f"[bold cyan]Agents CLI[/bold cyan] v{CLI_VERSION} [dim](Grok + Skills)[/dim]")
    console.print(f"Platform: [dim]{platform.system()} {platform.machine()}[/dim]")

    try:
        health = client.health()
        console.print(f"API: [bold green]online[/bold green] — {health.get('skills_registered', 0)} skills registered — provider: {health.get('llm_provider', health.get('provider', 'unknown'))} Grok-forced={health.get('grok_forced', False)}")
        # Tenta também /llm/grok/status
        try:
            grok = client.grok_status()
            console.print(f"Grok: [dim]{'configurado e forçado' if grok.get('grok_configured') else 'não configurado (fallback HF)'} — model={grok.get('model', 'none')}[/dim]")
        except Exception:
            pass
    except Exception:
        console.print("API: [bold red]unreachable[/bold red]")

    latest = _latest_known_version()
    if latest and _is_newer(latest, CLI_VERSION):
        console.print(f"\n[yellow]![/yellow] Update available: {latest}. Run [bold]agents update[/bold].")


def cli():
    app()


if __name__ == "__main__":
    cli()
