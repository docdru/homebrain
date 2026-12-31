import base64
import subprocess
from pathlib import Path

GROUP_INTERNAL = base64.b64encode(bytes(range(32))).decode()  # real ids: 32 bytes
# What the brain shows the gateway.
TOKEN = "test-token-" + "x" * 32
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
GROUP_ID = "group." + base64.b64encode(GROUP_INTERNAL.encode()).decode()


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, env={"PATH": "/usr/bin:/bin:/usr/local/bin",
                                          "HOME": str(cwd), "GIT_AUTHOR_NAME": "t",
                                          "GIT_AUTHOR_EMAIL": "t@example.org",
                                          "GIT_COMMITTER_NAME": "t",
                                          "GIT_COMMITTER_EMAIL": "t@example.org"}).stdout
