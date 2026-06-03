"""A tiny app that throws, to demo clawdmon end-to-end.

Run instrumented (SDK -> server):
    # terminal 1
    clawdmon serve
    # terminal 2
    PYTHONPATH=sdks/python python examples/buggy_app.py

Or run under the watcher (no SDK needed):
    clawdmon watch -- python examples/buggy_app.py
"""
import os
import sys

# Optional: instrument with the SDK if it's importable and a DSN is set.
if os.environ.get("CLAWDMON_DSN"):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "sdks", "python"))
    import clawdmon_sdk

    clawdmon_sdk.init(dsn=os.environ["CLAWDMON_DSN"], release="buggy-app@0.1.0")
    clawdmon_sdk.add_breadcrumb("starting up", category="lifecycle")


def parse_config(raw):
    # Bug: assumes 'port' is always present and an int.
    return {"port": int(raw["port"])}


def main():
    config = {"host": "localhost"}  # missing 'port'
    settings = parse_config(config)  # -> KeyError: 'port'
    print(settings)


if __name__ == "__main__":
    main()
