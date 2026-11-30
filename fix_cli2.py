with open("pr_agent/cli.py", "r") as f:
    lines = f.readlines()

# Find the function and rewrite it properly
new_lines = []
in_function = False
for i, line in enumerate(lines):
    if "@contextmanager" in line:
        in_function = True
        new_lines.append(line)
        continue
    
    if in_function:
        if "scope_data[\"settings\"] = copy.deepcopy(get_settings())" in line:
            new_lines.append(line)
            new_lines.append("    scope_data[\"installation_id\"] = get_settings().github.installation_id if get_settings().github.deployment_type == \"app\" else None\n")
            continue
        if "cm = request_cycle_context" in line:
            # Skip the corrupted lines until we find the try:
            continue
        if "try:" in line and "cm.__enter__" in lines[i-1]:
            new_lines.append("    cm = request_cycle_context(scope_data)\n")
            new_lines.append("    cm.__enter__()\n")
            new_lines.append(line)
            continue
        if "yield" in line and "scope_data[installation_id]" in lines[i-1]:
            # skip this corrupted line
            new_lines.append(line)
            continue
        if "# Fixed:" in line:
            # skip this corrupted line
            continue
        if "cm.__exit__" in line:
            new_lines.append(line)
            continue
        if "def _resolve_output_option" in line:
            in_function = False
            new_lines.append(line)
            continue
        # skip other lines in the function body
        if "scope_data[installation_id]" in line:
            continue
        if "    cm = request_cycle_context(scope_data)" in line:
            continue
        if "    cm.__enter__()" in line:
            continue
    else:
        new_lines.append(line)

with open("pr_agent/cli.py", "w") as f:
    f.writelines(new_lines)

print("Fixed")
