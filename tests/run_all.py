"""รันทุกชุดทดสอบ (Windows และ Linux)

    python tests/run_all.py [path/to/devdb]
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SUITES = ["test_server", "test_recovery", "test_chaos", "test_auth", "test_features", "test_sql", "test_ecosystem", "test_replication", "test_failover", "test_raft", "test_tls", "test_paged", "test_integrity", "test_limits", "test_memory", "test_monitor", "test_checkpoint", "test_ckpt_live", "test_parallel", "test_router", "test_mcp"]

env = dict(os.environ, PYTHONIOENCODING="utf-8")
failed = []
for name in SUITES:
    r = subprocess.run([sys.executable, os.path.join(HERE, name + ".py"), *sys.argv[1:]],
                       capture_output=True, text=True, encoding="utf-8", env=env)
    lines = (r.stdout or "").strip().splitlines()
    summary = lines[-1] if lines else "(no output)"
    print(f"{name:18} {summary}")
    if r.returncode != 0:
        failed.append(name)
        for ln in lines:
            if "FAIL" in ln:
                print("    " + ln.strip())
        if r.stderr.strip():
            print("    " + r.stderr.strip().splitlines()[-1])
print("\nall suites passed" if not failed else f"\nfailed: {', '.join(failed)}")
sys.exit(1 if failed else 0)
