with open("pr_agent/cli.py", "r") as f:
    content = f.read()

old_block = """@contextmanager
def _cli_settings_scope():
    \"\"\"Give one CLI invocation its own settings and target-derived caches.\"\"\"
    try:
        scope_data = context.copy()
    except Exception:
        scope_data = {}
    scope_data[\"settings\"] = copy.deepcopy(get_settings())
    for cache_key in _CLI_CONTEXT_CACHES:
        scope_data.pop(cache_key, None)

    cm = request_cycle_context(scope_data)
    cm.__enter__()
    try:
        yield
    finally:
        # Reset the context even when BaseException would skip the bare generators
