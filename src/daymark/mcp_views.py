"""Read one public Daymark view, rendering text or projecting data for MCP clients."""

from __future__ import annotations

from dataclasses import dataclass

from . import render
from .models import DomainError


def _summary(entity, now):
    return render.compact(render.list_record(entity, now))


def _plan_data(view, by, now):
    def card(entity):
        return {**_summary(entity, now), "plan": entity["plan"]}

    data = {
        **view,
        "project": _summary(view["project"], now),
        "tasks": [card(x) for x in view["tasks"]],
        # Lists an older server may not send.
        **{key: [_summary(x, now) for x in view[key]] for key in ("proposed", "untriaged", "unstaged") if key in view},
    }
    if by:
        data["groups"] = [
            {"label": label.replace("{n}", str(len(cards))), "items": [x["id"] for x in cards]}
            for label, cards in render.plan_groups(view, by)
        ]
    return data


@dataclass(frozen=True)
class StructuredView:
    data: dict
    text: str | None = None


def _proposal_detail(data, status, read_only):
    if status != "proposed":
        return data
    reported = data.get("decision_access")
    access = {"policy_allows": None}
    if isinstance(reported, dict) and type(reported.get("policy_allows")) is bool and isinstance(reported.get("actor"), str):
        access = {key: reported[key] for key in ("actor", "policy_allows")}
        if reported.get("rule") in ("any_writer", "named_deciders"):
            access["rule"] = reported["rule"]
    if read_only:
        access = {**access, "session_read_only": True}
    return {**data, "decision_access": access}


def read_view(tasks, args, *, read_only=False):
    """Each branch executes the same read for either format."""
    view = args["view"]
    structured = args.get("json", False)
    now = tasks.now()

    if view == "ready":
        filters = {
            "limit": args.get("limit", 20),
            "move": args.get("move"),
            "scope": args.get("scope"),
        }
        if "context" in args:
            filters["context"] = args["context"]
        if "project" in args:
            filters["project"] = args["project"]
        if args.get("explain"):
            data = tasks.explain_ready(**filters)
            if structured:
                return StructuredView({**data, "ready": [render.compact(row) for row in data["ready"]]})
            return render.ready_explanation(data)
        if structured:
            rows = tasks.ready_summary(**filters)
            return StructuredView({"items": [render.compact(row) for row in rows]})
        items = tasks.ready(**filters)
        return render.listing(items, now, "Nothing is ready.")

    if view == "find":
        if "project" in args:
            if other := next((key for key in ("after", "claimed", "archived", "source") if key in args), None):
                raise DomainError("invalid", f"find with project lists full matches; leave out {other}")
            items = tasks.find(
                args.get("text"),
                kind=args.get("kind", "task"),
                status=args.get("status"),
                scope=args.get("scope"),
                limit=args.get("limit", 50),
                project=args["project"],
            )
            if structured:
                return StructuredView({"items": [render.compact(item) for item in items]})
            return render.listing(items, now, "No matches.")
        if structured or {"kind", "status", "scope", "after", "claimed", "archived", "source"} & args.keys():
            page = tasks.search(
                args.get("text"),
                kind=args.get("kind", "task"),
                status=args.get("status"),
                scope=args.get("scope"),
                after=args.get("after"),
                limit=args.get("limit", 50),
                claimed=args.get("claimed", False),
                archived=args.get("archived", False),
                source=args.get("source"),
            )
            if structured:
                return StructuredView(page)
            return render.search_text(page, mcp=True)
        return render.listing(
            tasks.find(args.get("text"), limit=args.get("limit", 50), brief=True), now, "No matches."
        )

    if view == "show":
        if ("id" in args) == ("source" in args):
            raise DomainError("invalid", "show takes exactly one of id or source")
        id, source = args.get("id"), args.get("source")
        if "forecast" in args:
            if args.get("brief") or {"before_note", "note", "since_version"} & args.keys():
                raise DomainError("invalid", "Choose a recurrence forecast or another show detail")
            data = tasks.recurrence_forecast(id, action=args["forecast"], source=source)
            return StructuredView(data) if structured else render.recurrence_forecast_text(data)
        if "since_version" in args:
            if args.get("brief") or "note" in args or "before_note" in args:
                raise DomainError("invalid", "Choose a version comparison or a note/brief")
            data = tasks.changes_since(id, version=args["since_version"], source=source)
            return StructuredView(data) if structured else render.comparison_text(data)
        if "note" in args and (args.get("brief") or "before_note" in args):
            raise DomainError("invalid", "Choose a single note or a brief")
        if args.get("brief") or "before_note" in args:
            data = tasks.brief(id, before_note=args.get("before_note"), source=source)
            data = _proposal_detail(data, data["status"], read_only)
            return StructuredView(data) if structured else render.brief_text(data, timezone=tasks.timezone, mcp=True, source=source)
        if "note" in args:
            data = tasks.read_note(id, args["note"], source=source)
            return StructuredView(data) if structured else render.note_text(data)
        data = tasks.show(id, source=source)
        data = _proposal_detail(data, data["entity"]["status"], read_only)
        if structured:
            return StructuredView(render.detail_data(data, attributed_notes=True))
        return render.show_text(data, now, workspace=tasks.workspace, mcp=True)

    if view == "profiles":
        from .strategies import validate_profile
        from .strategies.profiles import PROFILES

        name = args.get("profile")
        if "strategy" in args:
            if name is not None:
                raise DomainError("invalid", "Choose either a profile or a strategy to inspect")
            data = tasks.profile_catalog(strategy=args["strategy"])
            return StructuredView(data) if structured else render.strategy_detail(data)
        if name in PROFILES:
            data = validate_profile(PROFILES[name])
            return StructuredView(data) if structured else render.profile_text(data)
        if name is not None:
            data = tasks.saved_profiles(name)
            return StructuredView(data) if structured else render.saved_profiles_text(data)
        catalog = tasks.profile_catalog()
        if structured:
            return StructuredView(catalog)
        saved = catalog["saved"]
        available = (
            "Saved profiles\n" + render.saved_profiles_text(saved)
            if saved is not None
            else "Saved profiles are available on the local database."
        )
        return (
            "Active "
            + render.profile_text(catalog["active"])
            + "\nBuilt-in profiles: "
            + ", ".join(catalog["builtins"])
            + "\n"
            + available
            + ("\nInstalled plugins: " + ", ".join(catalog["installed_plugins"]) if catalog.get("installed_plugins") else "")
            + ("\nClient plugins (preview on an explicit built-in base): " + ", ".join(catalog["client_plugins"]) if catalog.get("client_plugins") else "")
            + "\nAdjustments (defaults shown; use strategy for details): "
            + ", ".join(
                f"{name}.{key}={render.parameter_text(value)}" if key else name
                for name, params in catalog["adjustments"].items()
                for key, value in (params.items() or [(None, None)])
            )
        )

    if view == "advise":
        advice = tasks.advise(
            profile=args.get("profile"),
            settings=args.get("set", []),
            drops=args.get("drop", []),
            brief=True,
            context=args.get("context"),
            scope=args.get("scope"),
        )
        if structured:
            return StructuredView(
                {**advice.to_dict(), "picks": [_summary(x, advice.as_of or now) for x in advice.picks]}
            )
        return render.advice_text(advice, now, mcp=True)

    if view == "agenda":
        data = tasks.agenda(
            args.get("days", 7), scope=args.get("scope"), context=args.get("context"),
            deadlines=args.get("deadlines", False),
            local_day=args.get("local_day", False),
        )
        if structured:
            return StructuredView(render.agenda_data(data, now, brief=True))
        return render.agenda_text(data, now)

    if view == "plan":
        data = tasks.plan(args["id"])
        if structured:
            return StructuredView(_plan_data(data, args.get("by"), now))
        return render.plan_text(data, now, by=args.get("by") or "stage")

    if view == "roadmap":
        data = tasks.roadmap(args["id"])
        return StructuredView(data) if structured else render.roadmap_text(data, mcp=True)

    if view == "handoff":
        project_id = args.get("project")
        if args.get("id") is not None:
            if project_id is not None and project_id != args["id"]:
                raise DomainError("invalid", "Pass either project or id for handoff, not two different IDs")
            project_id = args["id"]
        data = tasks.handoff(
            project_id,
            for_actor=args.get("by"),
            since=args.get("after"),
            scope=args.get("scope"),
        )
        return StructuredView(data) if structured else render.handoff_text(data, mcp=True)

    if view == "bank":
        mode = args.get("mode", "list")
        if mode == "pick":
            items = tasks.bank_pick(fit=args.get("fit"), scope=args.get("scope"), project=args.get("project"),
                                    move=args.get("move"), limit=args.get("limit", 5))
        else:
            items = tasks.bank_list(due=mode == "due", scope=args.get("scope"), project=args.get("project"))
        if structured:
            return StructuredView({"mode": mode, "count": len(items), "items": [
                {**render.compact(render.list_record(x, now)), **({"due_because": x["due_because"]} if x.get("due_because") else {})}
                for x in items]})
        return render.bank_text(items, now)

    if view == "triage":
        rows = tasks.triage_queue(project=args.get("project"), scope=args.get("scope"))
        if structured:
            return StructuredView({"count": len(rows), "items": [render.compact(row) for row in rows]})
        return render.triage_queue_text(rows, mcp=True)

    if view == "projects":
        data = tasks.projects(scope=args.get("scope"))
        if structured:
            return StructuredView(
                {
                    **data,
                    "projects": [
                        {key: value for key, value in project.items() if key != "description"}
                        for project in data["projects"]
                    ],
                }
            )
        return render.projects_text(data)

    if view == "goal":
        data = tasks.goal_plan(args["id"])
        if structured:
            return StructuredView({**data, "goal": _summary(data["goal"], now)})
        return render.goal_text(data)

    if view == "goals":
        data = tasks.goals()
        return StructuredView(data) if structured else render.goals_text(data)

    if view == "activity":
        data = tasks.activity(after=args.get("after"), limit=args.get("limit", 20))
        return StructuredView(data) if structured else render.activity_text(data, mcp=True, limit=args.get("limit", 20))

    if view == "watch":
        # A tool call must return before the harness gives up on it, so one
        # call waits under a minute and hands back the cursor to continue from.
        data = tasks.watch(
            [args["id"]] if args.get("id") else (), after=args.get("after"), by=args.get("by"),
            timeout=30,
        )
        return StructuredView(data) if structured else render.watch_text(data, mcp=True)

    if view == "inbox":
        data = tasks.inbox(args.get("by"), after=args.get("after"))
        return StructuredView(data) if structured else render.inbox_text(data, mcp=True)

    if view == "digest":
        data = tasks.digest(args.get("by"))
        return StructuredView(data) if structured else render.digest_text(data, mcp=True)

    if view == "offer":
        from .exchange import encode

        data = tasks.offer(args["id"], origin=args["source"], expected_version=args["expected_version"])
        return StructuredView(data) if structured else encode(data)
    if view == "swarm":
        data = tasks.swarm(args["id"], for_actor=args.get("by"), max_active=args.get("max_active", 3))
        return StructuredView(data) if structured else render.swarm_text(data)
    if view == "guide":
        data = tasks.guide(args.get("id"), for_actor=args.get("by"))
        return StructuredView(data) if structured else render.guide_text(data)

    if view == "explore":
        data = tasks.explore(args.get("id"), scope=args.get("scope"))
        return StructuredView(data) if structured else render.explore_text(data)

    if view == "actors":
        items = tasks.actors(type=args.get("kind"), archived=bool(args.get("archived")))
        if structured:
            return StructuredView({"items": [render.compact(x) for x in items]})
        return render.actors_text(items)

    raise DomainError("invalid", "Unknown view")
