"""Observe fork worker resources before teardown, without a PID namespace dependency."""
from pathlib import Path


def usage(parent):
    result = {}
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            stat = (proc/"stat").read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if int(stat[1]) != parent:
            continue
        maps = (proc/"maps").read_text().splitlines()
        rss = next(int(s.split()[1]) for s in (proc/"smaps_rollup").read_text().splitlines()
                   if s.startswith("Rss:"))
        result[int(proc.name)] = (len(list((proc/"fd").iterdir())), len(maps),
                                  sum("x" in s.split()[1] for s in maps), rss)
    return result
