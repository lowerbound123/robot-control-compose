FROM python:3.11-slim-bookworm@sha256:f06d01d4ba3f8ad5af45a3ec87df19c1d317d8e8961edc0fabda61811af6f7cf AS wheels
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
COPY requirements.lock /tmp/requirements.lock
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip wheel --wheel-dir /wheels --require-hashes -r /tmp/requirements.lock

FROM python:3.11-slim-bookworm@sha256:f06d01d4ba3f8ad5af45a3ec87df19c1d317d8e8961edc0fabda61811af6f7cf AS runtime
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.lock /opt/llm-direction/requirements.lock
RUN --mount=type=bind,from=wheels,source=/wheels,target=/wheels \
    python -m pip install --no-cache-dir --no-index --no-deps /wheels/*.whl && python -m pip check
RUN python -c "from openai import OpenAI; c = OpenAI(api_key='build-check-not-a-key'); assert callable(c.decisions.create); c.close()"
ENV PYTHONPYCACHEPREFIX=/tmp/rc-pycache
WORKDIR /workspace

RUN --mount=type=bind,from=sdk-wheels,target=/sdk-wheels,ro \
    python -m pip install --no-index --find-links=/sdk-wheels 'rc-policy-sdk[host]==0.20.0' && python -m pip check
WORKDIR /workspace/policy/llm_direction
COPY . ./
ENV PYTHONPATH=/workspace/policy/llm_direction/src
ENTRYPOINT ["python", "-m", "rc_policy_sdk.host"]
CMD ["--host-id", "llm_direction", "--socket", "/run/robot-control/llm_direction.sock", "--policy-directory", "/workspace/policy/llm_direction"]
