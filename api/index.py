"""
Vercel entrypoint.

One Flask app == one serverless function, so we stay well inside the
Hobby plan's function limit. Vercel injects DATABASE_URL when you install
Neon from the Marketplace; nothing else needs configuring here.
"""
import os
import sys

# Make the project root importable so `import app` resolves.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app as application  # noqa: E402

# Vercel looks for `app` or `handler`
app = application
handler = application
