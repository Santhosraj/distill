# distill knowledge factory: one container serves agents (MCP + REST), the web app, and runs
# the curator on its own schedule. Its data lives in /factory (mount a volume there).
#
# The full python image (not -slim) already contains git, which versions the knowledge
# store, so the build needs no OS package mirror -- only PyPI.
FROM python:3.11

WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[embed,mcp,server]"

# The knowledge store is a git repository; commits are made as the curator.
RUN git config --global user.name "distill curator" \
 && git config --global user.email "curator@distill.local" \
 && git config --global --add safe.directory '*'

ENV FASTEMBED_CACHE_PATH=/factory/.cache/fastembed \
    PYTHONUNBUFFERED=1
WORKDIR /factory
EXPOSE 8780
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8780/openapi.json', timeout=4)" || exit 1
CMD ["distill", "serve", "--host", "0.0.0.0"]
