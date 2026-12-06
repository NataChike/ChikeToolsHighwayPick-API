from dataclasses import dataclass

@dataclass
class NameStats:
    observed: int
    new_names: int
    unresolved: int
    ambiguous: int
    ignored: int
    excluded_names: list[str]