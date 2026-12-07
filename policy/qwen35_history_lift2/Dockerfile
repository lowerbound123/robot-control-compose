ARG QWEN_RUNTIME_BASE=qwen-runtime-base
FROM python:3.11-slim-bookworm@sha256:f06d01d4ba3f8ad5af45a3ec87df19c1d317d8e8961edc0fabda61811af6f7cf AS wheels
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
COPY --from=policy-deps /requirements.lock /tmp/qwen35-history.lock
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip wheel --wheel-dir /wheels --require-hashes -r /tmp/qwen35-history.lock
RUN python -m pip install --no-cache-dir setuptools==75.8.2 wheel==0.45.1 packaging==26.3

FROM python:3.11-slim-bookworm@sha256:f06d01d4ba3f8ad5af45a3ec87df19c1d317d8e8961edc0fabda61811af6f7cf AS qwen-runtime-base
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 HF_HOME=/data/huggingface
# Triton builds its CUDA launcher in the execution container on first use.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 gcc libc6-dev && rm -rf /var/lib/apt/lists/*
COPY --from=policy-deps /requirements.lock /opt/qwen35-history/requirements.lock
# Bind the wheelhouse only for installation; it must not double the final image size.
RUN --mount=type=bind,from=wheels,source=/wheels,target=/wheels \
    python -m pip install --no-cache-dir --no-index --no-deps /wheels/*.whl && python -m pip check && \
    mkdir -p /opt/rc-policy-base && echo sagevla-public-dependencies-v1 > /opt/rc-policy-base/public-deps-v1
ENV PYTHONPYCACHEPREFIX=/tmp/rc-pycache TRITON_CACHE_DIR=/tmp/rc-triton-cache
WORKDIR /workspace

FROM ${QWEN_RUNTIME_BASE} AS runtime
# Reuse only the dependency stage. Complete policy images can contain retired source layers.
RUN --mount=type=bind,from=policy-deps,source=/requirements.lock,target=/tmp/expected.lock \
    test ! -e /workspace/policy && \
    grep -Fxq sagevla-public-dependencies-v1 /opt/rc-policy-base/public-deps-v1 && \
    cmp /tmp/expected.lock /opt/qwen35-history/requirements.lock
COPY --from=kernel-deps /kernels.lock /opt/qwen35-kernels.lock
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --only-binary=:all: --no-deps --require-hashes -r /opt/qwen35-kernels.lock && \
    python -m pip check && \
    python -c "import torch; from causal_conv1d import causal_conv1d_fn, causal_conv1d_update"

RUN --mount=type=bind,from=sdk-wheels,target=/sdk-wheels,ro \
    python -m pip install --force-reinstall --no-deps --no-index --find-links=/sdk-wheels 'rc-policy-sdk[host]==0.20.0' && python -m pip check
WORKDIR /workspace/policy/qwen35_history_lift2
COPY . ./
ENV PYTHONPATH=/workspace/policy/qwen35_history_lift2/src:/workspace/policy/qwen35_history_lift2/vendor
COPY vendor/lerobot/policies/qwen3_5vla/transformers_replace/models/qwen3_5/modeling_qwen3_5.py /usr/local/lib/python3.11/site-packages/transformers/models/qwen3_5/modeling_qwen3_5.py
RUN python -c "from rc_qwen35_history_lift2.patches import check; check()"
ENTRYPOINT ["python", "-m", "rc_policy_sdk.host"]
CMD ["--host-id", "qwen35_history_lift2", "--socket", "/run/robot-control/qwen35_history_lift2.sock", "--policy-directory", "/workspace/policy/qwen35_history_lift2"]

FROM runtime AS test
COPY --from=policy-deps /test-requirements.lock /tmp/test.lock
RUN python -m pip install --no-cache-dir -r /tmp/test.lock && python -m pip check
ENTRYPOINT ["python", "-m", "pytest"]
CMD ["-q", "tests"]
