from langgraph.prebuilt import ToolExecutor, ToolInvocation


def add(a: int, b: int) -> int:
    return a + b


EXECUTOR = ToolExecutor([add])


def run_tool(name: str, args: dict):
    return EXECUTOR.invoke(ToolInvocation(tool=name, tool_input=args))
