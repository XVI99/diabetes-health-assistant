"""Clean up only the verified descendants of a process owned by an experiment."""

import psutil


def stop_process_tree(process, *, expected_pid=None):
    """Handle Windows venv launchers whose PID differs from the Python worker PID."""
    try:
        parent = psutil.Process(process.pid)
        descendants = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        process.wait(timeout=10)
        return {"pids": [], "expected_exit_code": None}
    owned = {item.pid: item for item in [parent, *descendants]}
    if expected_pid is not None and expected_pid not in owned:
        raise RuntimeError("Reported worker is not a descendant of the experiment launcher")
    # Stop children first; never enumerate unrelated Python processes for cleanup.
    for item in [*reversed(descendants), parent]:
        try:
            item.kill()
        except psutil.NoSuchProcess:
            pass
    exit_code = None
    for pid, item in owned.items():
        try:
            code = item.wait(timeout=10)
            if pid == expected_pid:
                exit_code = code
        except psutil.NoSuchProcess:
            pass
    process.wait(timeout=10)
    return {"pids": sorted(owned), "expected_exit_code": exit_code}
