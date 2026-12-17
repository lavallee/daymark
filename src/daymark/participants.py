"""Resolve people and actors consistently on both sides of a guarded write."""

from .errors import DomainError


class Directory:
    def __init__(self, engine, *workspace):
        self.engine = engine
        self._ws = workspace

    @staticmethod
    def _missing(exc):
        return getattr(exc, "code", None) == "not_found" or (
            getattr(exc, "status_code", None) == 404
        )

    def _actor_match(self, item, wanted, fold_text):
        if fold_text(item["title"].strip()) == wanted:
            return True
        if item["kind"] == "actor":
            if any(fold_text(alias.strip()) == wanted for alias in item.get("aliases") or ()):
                return True
            principal = item.get("messaging_principal")
            if principal and fold_text(principal.strip()) == wanted:
                return True
        return False

    def person(self, value, *, inbox=False):
        """An actor or person's ID from an ID, name, alias, or messaging principal
        (exact, ignoring case). An unknown name is refused on writes. Inbox reads
        require a unique person or actor and return None otherwise."""
        try:
            found = self.engine.get(*self._ws, value)
            if found["kind"] in {"person", "principal", "actor"}:
                return found["id"] if not inbox or found["kind"] in {"person", "actor"} else None
        except Exception as exc:  # client and store raise different types
            if not self._missing(exc):
                raise
        from .search import fold_text

        wanted = fold_text(value.strip())
        matches = [
            item
            for kind in ("actor", "person", "principal")
            for item in self.engine.list(*self._ws, kind=kind)
            if self._actor_match(item, wanted, fold_text)
        ]
        if inbox:
            return (
                matches[0]["id"]
                if len(matches) == 1 and matches[0]["kind"] in {"person", "actor"}
                else None
            )
        if len(matches) > 1:
            raise DomainError(
                "invalid", "Several actors or people have that name; use an ID", sorted(item["id"] for item in matches)
            )
        if matches:
            return matches[0]["id"]
        raise DomainError(
            "invalid",
            "No person or actor in this workspace has that ID or name",
            ['Add them first: daymark actor add "NAME" --type person (or --kind person)'],
        )

    def names(self, name):
        """Resolve an actor name to (canonical_id, matching_names_set, actor_entity_or_None).

        When ``name`` uniquely matches an actor or person, all of its known spellings
        (id, title, aliases, messaging_principal, plus the requested name) match in inbox
        and digest reads. When no actor record matches, falls back to exact ``name``.
        """
        actor_id = self.person(name, inbox=True)
        if actor_id is None:
            return name, {name}, None
        try:
            entity = self.engine.get(*self._ws, actor_id)
        except Exception as exc:
            if not self._missing(exc):
                raise
            return name, {name}, None
        names = {name, entity["id"], *(entity.get("aliases") or ())}
        # Titles may be shared. An ambiguous display name must never route
        # a question to an unrelated actor who has the same title.
        if len(entity["title"]) <= 200 and self.person(entity["title"], inbox=True) == entity["id"]:
            names.add(entity["title"])
        if entity.get("messaging_principal"):
            names.add(entity["messaging_principal"])
        return entity["id"], {s for s in names if 1 <= len(s) <= 200}, entity
