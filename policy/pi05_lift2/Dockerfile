FROM python:3.12.15-slim-bookworm@sha256:6a0e06f5ba0b373d051aabd3fffb9b873f27f9a2a3a14bcbe37dee6f0e3bbc70 AS wheels
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
COPY --from=policy-deps /requirements.lock /tmp/pi05.lock
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip wheel --wheel-dir /wheels --require-hashes -r /tmp/pi05.lock
RUN python -m pip install --no-cache-dir setuptools==81.0.0 wheel==0.45.1 packaging==25.0

FROM python:3.12.15-slim-bookworm@sha256:6a0e06f5ba0b373d051aabd3fffb9b873f27f9a2a3a14bcbe37dee6f0e3bbc70 AS runtime
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 HOME=/tmp USER=robot-control LOGNAME=robot-control \
    HF_HOME=/data/huggingface HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
COPY --from=policy-deps /requirements.lock /opt/pi05/requirements.lock
RUN --mount=type=bind,from=wheels,source=/wheels,target=/wheels \
    python -m pip install --no-cache-dir --no-index --no-deps /wheels/*.whl && python -m pip check
COPY --from=policy-deps /install_transformers_patch.py /opt/pi05/install_transformers_patch.py
COPY --from=policy-deps /transformers_patch /opt/pi05/transformers_patch
RUN python /opt/pi05/install_transformers_patch.py
ENV PYTHONPYCACHEPREFIX=/tmp/rc-pycache
WORKDIR /workspace

RUN --mount=type=bind,from=sdk-wheels,target=/sdk-wheels,ro \
    python -m pip install --no-index --find-links=/sdk-wheels 'rc-policy-sdk[host]==0.20.0' && python -m pip check
WORKDIR /workspace/policy/pi05_lift2
COPY . ./
ENV PYTHONPATH=/workspace/policy/pi05_lift2/src
ENTRYPOINT ["python", "-m", "rc_policy_sdk.host"]
CMD ["--host-id", "pi05_lift2", "--socket", "/run/robot-control/pi05_lift2.sock", "--policy-directory", "/workspace/policy/pi05_lift2"]

FROM runtime AS test
COPY --from=policy-deps /test-requirements.lock /tmp/test.lock
RUN python -m pip install --no-cache-dir --require-hashes -r /tmp/test.lock && python -m pip check
ENTRYPOINT ["python", "-m", "pytest"]
CMD ["-q", "tests"]
