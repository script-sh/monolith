from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ValueObject:
    """Immutable and compared by value; subclasses validate in __post_init__."""
