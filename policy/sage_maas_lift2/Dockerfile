FROM python:3.11-slim-bookworm@sha256:f06d01d4ba3f8ad5af45a3ec87df19c1d317d8e8961edc0fabda61811af6f7cf AS wheels
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
COPY --from=policy-deps /build-requirements.lock /tmp/build.lock
RUN --mount=type=cache,target=/root/.cache/pip python -m pip install --require-hashes -r /tmp/build.lock
COPY --from=policy-deps /requirements.lock /tmp/runtime.lock
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip wheel --no-build-isolation --wheel-dir /wheels --require-hashes -r /tmp/runtime.lock

FROM python:3.11-slim-bookworm@sha256:f06d01d4ba3f8ad5af45a3ec87df19c1d317d8e8961edc0fabda61811af6f7cf AS runtime
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONPYCACHEPREFIX=/tmp/rc-pycache
COPY --from=policy-deps /requirements.lock /opt/internvla-maas/requirements.lock
RUN --mount=type=bind,from=wheels,source=/wheels,target=/wheels \
    python -m pip install --no-cache-dir --no-index --no-deps /wheels/*.whl && python -m pip check
WORKDIR /workspace

RUN --mount=type=bind,from=sdk-wheels,target=/sdk-wheels,ro \
    python -m pip install --no-index --find-links=/sdk-wheels 'rc-policy-sdk[host]==0.20.0' && python -m pip check
WORKDIR /workspace/policy/sage_maas_lift2
COPY . ./
ENV PYTHONPATH=/workspace/policy/sage_maas_lift2/src
ENTRYPOINT ["python", "-m", "rc_policy_sdk.host"]
CMD ["--host-id", "sage_maas_lift2", "--socket", "/run/robot-control/sage_maas_lift2.sock", "--policy-directory", "/workspace/policy/sage_maas_lift2"]

FROM runtime AS test
COPY --from=policy-deps /test-requirements.lock /tmp/test.lock
RUN python -m pip install --no-cache-dir --require-hashes -r /tmp/test.lock && python -m pip check
ENTRYPOINT ["python", "-m", "pytest"]
CMD ["-q", "tests"]
