FROM nvcr.io/nvidia/isaac-sim:5.1.0 AS runtime
USER root
ENV PYTHONUNBUFFERED=1 DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends build-essential python3-dev python3-venv && rm -rf /var/lib/apt/lists/*
COPY connector/isaacsim/requirements.lock /tmp/requirements.lock
RUN python3 -m venv /opt/rc-sdk && /opt/rc-sdk/bin/python -m pip install --no-cache-dir -r /tmp/requirements.lock && \
    /isaac-sim/python.sh -m pip install --no-cache-dir --target /opt/rc-kit posix-ipc==1.3.2
ENV PATH="/opt/rc-sdk/bin:${PATH}"
WORKDIR /isaac-sim
ENTRYPOINT []
