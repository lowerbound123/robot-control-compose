FROM python:3.14-slim-bookworm@sha256:945c2676dc2b18e0c1f16879244122c57c0ffede60006bf3df159c507a31bcae AS builder
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
COPY build-requirements.lock /tmp/build.lock
RUN python -m pip install --require-hashes -r /tmp/build.lock
COPY requirements.lock /tmp/policy.lock
RUN python -m pip wheel --wheel-dir /wheels -r /tmp/policy.lock
COPY pyproject.toml LICENSE.md /policy/
COPY src /policy/src
RUN python -m pip wheel --no-deps --no-build-isolation --wheel-dir /policy-wheels /policy

FROM python:3.14-slim-bookworm@sha256:945c2676dc2b18e0c1f16879244122c57c0ffede60006bf3df159c507a31bcae AS runtime
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY --from=builder /wheels /wheels
COPY requirements.lock /tmp/policy.lock
RUN python -m pip install --no-index --find-links=/wheels -r /tmp/policy.lock && \
    python -m pip check && rm -rf /wheels /tmp/policy.lock
ENV PYTHONPYCACHEPREFIX=/tmp/rc-pycache
WORKDIR /workspace

RUN --mount=type=bind,from=sdk-wheels,target=/sdk-wheels,ro \
    python -m pip install --no-index --find-links=/sdk-wheels 'rc-policy-sdk[host]==0.20.0' && python -m pip check
COPY --from=builder /policy-wheels /policy-wheels
RUN python -m pip install --no-index --no-deps /policy-wheels/*.whl && \
    python -m pip check && rm -rf /policy-wheels
WORKDIR /workspace/policy/example
COPY . ./
ENV PYTHONPATH=/workspace/policy/example/src
ENTRYPOINT ["python", "-m", "rc_policy_sdk.host"]
CMD ["--host-id", "example", "--socket", "/run/robot-control/example.sock", "--policy-directory", "/workspace/policy/example"]
