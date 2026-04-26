"""Privacy budget composition accountant."""


def sequential_compose(epsilons: list[float]) -> float:
    """Total epsilon under sequential composition equals the sum of per-query epsilons."""
    return sum(epsilons)
