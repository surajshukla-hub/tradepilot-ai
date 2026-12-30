"""Fails when the tree contains secrets, private files or real-looking contact data.  python scripts/check_package.py [folder]"""
import re
import sys
from pathlib import Path

root = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parents[1])
SKIP = {"node_modules", ".git", "dist", "__pycache__", ".venv", "test-results", ".mypy_cache", ".ruff_cache", ".pytest_cache"}
BAD_NAMES = re.compile(r"^(\.env(\..+)?|id_rsa.*|.*\.(pem|key|p12|pfx|dump|sqlite3?|log)|\.netrc|credentials.*)$")
SECRETS = {
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "Anthropic or OpenAI key": r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}", "Brave key": r"\bBSA[A-Za-z0-9_-]{24,}", "AWS key": r"\bAKIA[0-9A-Z]{16}\b", "GitHub token": r"\bgh[pousr]_[A-Za-z0-9]{30,}",
    "filled-in secret": r"(?m)^(?:POSTGRES_PASSWORD|TP_SECRET_\w+|TP_DEMO_PASSWORD|TP_BOOTSTRAP_OWNER_PASSWORD)=(?!replace-with|\s*$).+",
}
MAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
RESERVED = re.compile(r"(\.example|\.invalid|\.test|\.localhost|example\.(com|org|net))$", re.I)
problems, files = [], 0
for p in sorted(root.rglob("*")):
    if not p.is_file() or SKIP & set(p.relative_to(root).parts):
        continue
    files += 1
    rel = p.relative_to(root)
    if BAD_NAMES.match(p.name) and p.name != ".env.example":
        problems.append(f"{rel}: this kind of file must not be packaged")
    try:
        text = p.read_text("utf-8")
    except UnicodeDecodeError:
        continue
    for name, pattern in SECRETS.items():
        if p.name != "check_package.py" and re.search(pattern, text):
            problems.append(f"{rel}: looks like a {name}")
    if p.name not in ("package-lock.json",) and not p.name.endswith(".lock"):
        for m in MAIL.finditer(text):
            if not RESERVED.search(m.group(1)) and not re.search(r"^[\w-]+/|\.(png|svg)$", m.group(0)):
                problems.append(f"{rel}: address outside the reserved test domains: {m.group(0)}")
print(f"{files} files checked")
print("\n".join(problems) or "No secrets, private files or real contact data found")
sys.exit(bool(problems))
