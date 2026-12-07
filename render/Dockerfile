# The quote renderer (`render` service, quote_engine/BUILD_PLAN.md Part 1). Same recipe as the memory test that
# passed on this server (quote_engine/render_test/Dockerfile, RENDER_TIMES.md):
# Python 3.12+: the engine uses 3.12 f-string syntax. libatomic1: Playwright's node needs it on slim (the build
# failed without it, 2026-12-07). libjpeg-turbo-progs: jpegtran, for fit_size.py's lossless step.
# The engine itself is NOT in this image: it is copied once to /opt/poster/data/quotes/engine (locked, not in git),
# and the runner renders nothing until `lock.py verify` passes there.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 libjpeg-turbo-progs \
 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
 && python -m playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY quotes_runner.py fit_size.py ./
CMD ["python", "-u", "quotes_runner.py"]
