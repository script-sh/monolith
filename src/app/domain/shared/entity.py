from dataclasses import dataclass


@dataclass(eq=False, kw_only=True)
class Entity[IdT]:
    """Compared by id; two unpersisted entities are equal only if they are the same object."""

    id: IdT | None = None

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Entity) or type(other) is not type(self):
            return NotImplemented
        if self.id is None or other.id is None:
            return other is self
        return bool(self.id == other.id)

    def __hash__(self) -> int:
        if self.id is None:
            return object.__hash__(self)
        return hash((type(self).__name__, self.id))
