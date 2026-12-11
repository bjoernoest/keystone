from langgraph.types import interrupt


def check(amount: int) -> str:
    if amount > 1000:
        interrupt("Orders above 1000 need a human to approve them")
    return "ok"


def validator(schemas):
    return {s.__name__: s for s in schemas}
