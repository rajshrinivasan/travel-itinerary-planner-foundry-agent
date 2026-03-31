"""
Launcher — starts all three A2A agent microservices in subprocesses,
then runs either the CLI orchestrator or the web server in the foreground.

Usage:
    python start_services.py           # CLI mode (default)
    python start_services.py --web     # Web UI at http://localhost:8000

Press Ctrl+C to stop everything.
"""

import subprocess
import sys
import time
import signal
import os
from pathlib import Path

BASE = Path(__file__).parent
SERVICES = [
    ("Flight Agent",      BASE / "services" / "flight_agent"     / "server.py", 8001),
    ("Hotel Agent",       BASE / "services" / "hotel_agent"      / "server.py", 8002),
    ("Activities Agent",  BASE / "services" / "activities_agent" / "server.py", 8003),
]


def start_service(name: str, script: Path, port: int) -> subprocess.Popen:
    print(f"  Starting {name} on port {port}...")
    proc = subprocess.Popen(
        [sys.executable, str(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(script.parent),  # set cwd so relative 'adapters' import resolves
    )
    return proc


def main():
    web_mode = "--web" in sys.argv

    procs = []
    print("\n-- Starting A2A agent services --")
    for name, script, port in SERVICES:
        proc = start_service(name, script, port)
        procs.append((name, proc))

    print("  Waiting for services to initialise...")
    time.sleep(3)

    for name, proc in procs:
        if proc.poll() is not None:
            print(f"  ERROR: {name} exited early")
            _, stderr = proc.communicate()
            print(stderr.decode(errors="replace"))
            for _, p in procs:
                p.terminate()
            sys.exit(1)

    print("  All services running.\n")

    def shutdown(sig, frame):
        print("\nShutting down services...")
        for _, proc in procs:
            proc.terminate()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    if web_mode:
        print("Starting web UI at http://localhost:8000 ...\n")
        entrypoint = BASE / "web" / "server.py"
    else:
        entrypoint = BASE / "orchestrator" / "agent.py"

    subprocess.run([sys.executable, str(entrypoint)])

    for _, proc in procs:
        proc.terminate()


if __name__ == "__main__":
    main()
