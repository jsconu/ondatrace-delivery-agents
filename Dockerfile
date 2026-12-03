# Plain, explicit container build -- switched away from Railway's Railpack auto-detection after
# three consecutive deploy failures ("uvicorn: command not found" / "No module named uvicorn")
# traced to Railpack's Python provider excluding its own build-time venv from the deploy image
# (confirmed against its own source, and matching a long-standing, still-unresolved upstream
# issue: railwayapp/railpack#130). Installing straight into the base image's site-packages with
# no venv indirection sidesteps that whole class of problem.
# Docker's official Python image, mirrored on ECR to avoid Docker Hub pull limits.
FROM public.ecr.aws/docker/library/python:3.13-slim

WORKDIR /app

# The full source must be present before `pip install .` -- Hatchling (this project's build
# backend) needs the real src/pmo_agents/ tree to build the package, not just pyproject.toml's
# metadata. Confirmed live: copying only pyproject.toml here produced a container that started
# but crashed on its first import with "ModuleNotFoundError: No module named 'pmo_agents'".
COPY . .
RUN pip install --no-cache-dir .

# $PORT is injected by Railway at runtime. The WEB service runs scripts/railway_predeploy.py as
# Railway's pre-deploy command; migrations are deliberately not baked into every container start.
# One image, two services. SERVICE_ROLE=worker runs the background worker (a second Railway service
# from this same repo); anything else runs the web app. `exec` so the process gets Railway's SIGTERM
# directly and the worker can finish its current job before stopping.
# Forwarded headers are only honored from Railway's edge, which connects from 100.0.0.0/8; a caller
# on *.railway.internal skips the edge and could otherwise set its own X-Forwarded-For/-Proto.
# The edge's X-Forwarded-For ends in a CDN hop outside that range, so request.client.host (and
# uvicorn's access log) shows that hop, not the visitor -- rate limiting reads X-Real-IP instead
# (webapp/rate_limit.py::_client_ip).
CMD ["sh", "-c", "if [ \"$SERVICE_ROLE\" = worker ]; then exec python -m pmo_agents.worker --loop; else exec uvicorn webapp.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips=100.0.0.0/8; fi"]
