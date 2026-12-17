"""Test the pinned compiled Memory callbacks and independent SQL snapshots."""
from pathlib import Path
import sys

if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 3:
        raise SystemExit("requires an audited registered guest and staged server")
    sys.path.insert(0,str(Path.cwd()/"tests"))
    import dd_callbacks
    import dd_mutations
    dd_callbacks.run(Path(sys.argv[1])/"probe.elf", dd_mutations.snapshot)
