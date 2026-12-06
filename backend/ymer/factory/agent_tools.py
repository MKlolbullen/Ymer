"""Which skills and MCP connectors a Factory project's builds may use.

``FactoryProject.agent_tools`` is ``{"skills": [...], "connectors": [...]}``:

- ``skills``: skill names (``ymer.factory.skills``). Left out, the factory follows the
  server's defaults (every skill marked ``default: true``), so new skills reach it.
- ``connectors``: ids from ``YMER_MCP_SERVERS`` (``ymer.factory.mcp``). None unless an
  editor turns one on: a connector reaches outside Ymer.

When a build is queued, :func:`for_run` stores the skills' full text and the connector
ids on the run, so retries and recovery build with exactly what was chosen then.
"""

from typing import Any

from werkzeug.exceptions import UnprocessableEntity

from ymer.factory.mcp import connectors_for
from ymer.factory.skills import skills_for
from ymer.models import FactoryProject


def chosen(project: FactoryProject) -> dict[str, Any]:
    value = project.agent_tools
    return value if isinstance(value, dict) else {}


def chosen_skills(project: FactoryProject, settings: Any) -> list[str]:
    """The skill names a build of this factory would get now."""
    offered = skills_for(settings)
    picked = chosen(project).get("skills")
    if not isinstance(picked, list):
        return [s.name for s in offered if s.default]
    names = {s.name for s in offered}
    return [n for n in picked if n in names]


def chosen_connectors(project: FactoryProject, settings: Any) -> list[str]:
    picked = chosen(project).get("connectors")
    if not isinstance(picked, list):
        return []
    offered = {c.id for c in connectors_for(settings)}
    return [c for c in picked if c in offered]


def clean(body: dict[str, Any], settings: Any) -> dict[str, Any]:
    """A choice from a request, checked against what the server offers."""
    unknown = sorted(set(body) - {"skills", "connectors"})
    if unknown:
        raise UnprocessableEntity(f"Unknown field(s): {', '.join(unknown)}.")
    out: dict[str, Any] = {}
    skills = body.get("skills")
    if skills is not None:
        if not isinstance(skills, list) or not all(isinstance(s, str) for s in skills):
            raise UnprocessableEntity("skills must be a list of skill names, or null.")
        offered = {s.name for s in skills_for(settings)}
        missing = [s for s in skills if s not in offered]
        if missing:
            raise UnprocessableEntity(f"This server has no skill called {missing[0]!r}.")
        out["skills"] = list(dict.fromkeys(skills))
    connectors = body.get("connectors")
    if connectors is not None:
        if not isinstance(connectors, list) or not all(isinstance(c, str) for c in connectors):
            raise UnprocessableEntity("connectors must be a list of connector ids.")
        offered = {c.id for c in connectors_for(settings)}
        missing = [c for c in connectors if c not in offered]
        if missing:
            raise UnprocessableEntity(f"This server has no connector called {missing[0]!r}.")
        if connectors:
            out["connectors"] = list(dict.fromkeys(connectors))
    return out


def tools_json(project: FactoryProject, settings: Any) -> dict[str, Any]:
    picked = chosen(project)
    return {
        "skills_enabled": bool(getattr(settings, "factory_skills", True)),
        "skills": {
            # null: the server's defaults
            "chosen": picked.get("skills") if isinstance(picked.get("skills"), list) else None,
            "effective": chosen_skills(project, settings),
            "options": [s.public() for s in skills_for(settings)],
        },
        "connectors": {
            "chosen": chosen_connectors(project, settings),
            "options": [c.public() for c in connectors_for(settings)],
        },
    }


def for_run(project: FactoryProject, settings: Any) -> dict[str, Any]:
    """What a build queued now works with (stored in the run's context)."""
    names = set(chosen_skills(project, settings))
    return {
        "skills": [s.pinned() for s in skills_for(settings) if s.name in names],
        "connectors": chosen_connectors(project, settings),
    }
