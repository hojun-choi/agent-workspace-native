FROM python:3.13-slim-bookworm@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /portal
RUN pip install starlette==1.6.0 uvicorn==0.52.1 httpx==0.28.1 websockets==16.0
COPY --chmod=0444 bridge.py .
USER 1000:1000
EXPOSE 18780
CMD ["python", "-m", "uvicorn", "bridge:app", "--host", "0.0.0.0", "--port", "18780", "--no-proxy-headers", "--no-access-log"]
