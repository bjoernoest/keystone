from langgraph.errors import NodeInterrupt
from langgraph.prebuilt import ValidationNode


def check(amount: int) -> str:
    if amount > 1000:
        raise NodeInterrupt("Orders above 1000 need a human to approve them")
    return "ok"


def validator(schemas):
    return ValidationNode(schemas)
