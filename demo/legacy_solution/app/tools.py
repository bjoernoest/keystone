def add(a: int, b: int) -> int:
    return a + b


TOOLS = {"add": add}


def run_tool(name: str, args: dict):
    return TOOLS[name](**args)
